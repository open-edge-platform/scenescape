# SPDX-FileCopyrightText: (C) 2023 - 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import os
import math
import tempfile

from typing import Tuple
import numpy as np
import open3d as o3d
import trimesh
from PIL import Image
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
from scene_common import log

MESH_FLATTEN_Z_SCALE = 1000 # This is a calibrated value, used to make mesh look like a flat map.
VECTOR_PROPERTIES = ['base_color', 'emissive_color']
SCALAR_PROPERTIES = ['metallic', 'roughness', 'reflectance']
POISSON_DEPTH = 8

# Fraction of a reconstructed mesh's faces a connected component must contain to
# count as a distinct "surface" rather than incidental debris.
MESH_SIGNIFICANT_COMPONENT_FRACTION = 0.15

# Two significant components are treated as the same physical surface when the
# minimum distance between them is within this fraction of the mesh's overall
# bounding-box diagonal.
MESH_COMPONENT_SEPARATION_FRACTION = 0.01

# Number of vertices sampled per component when measuring inter-component
# distances, to keep the KD-tree queries fast on large reconstructions.
MESH_DISTANCE_SAMPLE_SIZE = 4000

def materialRecordToMaterial(mat_record):
  mat = o3d.visualization.Material('defaultLit')
  for key in VECTOR_PROPERTIES:
    value = getattr(mat_record, key)
    mat.vector_properties[key] = value

  for key in SCALAR_PROPERTIES:
    if hasattr(mat_record, key):
      value = getattr(mat_record, key)
      mat.scalar_properties[key] = value

  # Convert texture maps
  if mat_record.albedo_img is not None:
    mat.texture_maps['albedo'] = o3d.t.geometry.Image.from_legacy(
        mat_record.albedo_img)
  if mat_record.normal_img is not None:
    mat.texture_maps['normal'] = o3d.t.geometry.Image.from_legacy(
        mat_record.normal_img)
  if mat_record.ao_rough_metal_img is not None:
    mat.texture_maps['ao_rough_metal'] = o3d.t.geometry.Image.from_legacy(
        mat_record.ao_rough_metal_img)
  return mat

def getCumulativeTransform(graph, node_name, visited_nodes):
  transform = trimesh.transformations.identity_matrix()
  current_node = node_name

  if current_node not in visited_nodes:
    if current_node not in graph.nodes:
      raise ValueError(f"Node {current_node} not found in graph.")

    node_data = graph[current_node]
    if not isinstance(node_data, tuple) or len(node_data) != 2:
      raise ValueError(f"Node data for {current_node} is invalid: {node_data}")

    matrix, parent = node_data
    transform = matrix @ transform
    visited_nodes.add(current_node)
    current_node = parent

  return transform

def getAlbedoTexture(mesh):
  albedo_texture = None
  if 'materials' in mesh.metadata:
    for material in mesh.metadata['materials']:
      if 'baseColorTexture' in material:
        albedo_texture = material['baseColorTexture']
        break
  return albedo_texture

def _prepareMeshMaterial(material: trimesh.visual.material.PBRMaterial) -> None:
  """Apply glTF defaults and bake color factors before Trimesh atlas packing."""
  if material.alphaMode == "MASK" and material.alphaCutoff is None:
    material.alphaCutoff = 0.5

  if material.baseColorTexture is not None and material.baseColorFactor is not None:
    # Trimesh 4.11.5's packer multiplies byte-valued factors without normalizing them.
    rgba = np.array(material.baseColorTexture.convert("RGBA"), dtype=np.float64) / 255.0
    factor = trimesh.visual.color.to_float(material.baseColorFactor)
    linear_rgb = trimesh.visual.color.srgb_to_linear(rgba[..., :3])
    rgba[..., :3] = trimesh.visual.color.linear_to_srgb(linear_rgb * factor[:3])
    rgba[..., 3] *= factor[3]
    material.baseColorTexture = Image.fromarray(
        np.round(np.clip(rgba, 0.0, 1.0) * 255).astype(np.uint8))
    material.baseColorFactor = None

def _transformMeshInstance(mesh: trimesh.Trimesh, transform: np.ndarray) -> trimesh.Trimesh:
  """Copy and transform an instance, preserving visuals and glTF material defaults."""
  transformed_mesh = mesh.copy()
  transformed_mesh.apply_transform(transform)

  if transformed_mesh.visual.kind == "texture":
    material = transformed_mesh.visual.material
    if isinstance(material, trimesh.visual.material.PBRMaterial):
      _prepareMeshMaterial(material)

  if hasattr(transformed_mesh.visual, "uv") and transformed_mesh.visual.uv is not None:
    transformed_mesh.visual.uv = transformed_mesh.visual.uv.copy()

  if 'materials' in mesh.metadata:
    transformed_mesh.metadata['materials'] = mesh.metadata['materials']

  albedo_texture = getAlbedoTexture(mesh)
  if albedo_texture:
    transformed_mesh.metadata['albedo_texture'] = albedo_texture
  return transformed_mesh

def mergeMesh(scene):
  """Flatten all geometry instances into the scene base frame and merge them."""
  transformed_meshes = []
  geometry_nodes = scene.graph.nodes_geometry

  for instance_index, node_name in enumerate(geometry_nodes, start=1):
    transform, geometry_name = scene.graph[node_name]
    mesh = scene.geometry[geometry_name]

    transformed_meshes.append(_transformMeshInstance(mesh, transform))

  merged_mesh = trimesh.util.concatenate(transformed_meshes)
  if isinstance(merged_mesh, trimesh.PointCloud):
    log.warning("Merged mesh is a PointCloud, returning original scene.")
    return scene

  if any(mesh.visual.kind == "texture" for mesh in transformed_meshes) and merged_mesh.visual.kind != "texture":
    raise ValueError("Mesh merge lost materials or textures during visual concatenation.")

  # Sanitize out-of-bounds face indices before any operation that builds a
  # vertex-indexed structure (e.g. fix_normals' sparse adjacency matrix).
  # Concatenating malformed submeshes can leave faces referencing vertices
  # past the end of the merged vertex array.
  valid_face_mask = np.all(merged_mesh.faces < len(merged_mesh.vertices), axis=1)
  if not valid_face_mask.all():
    n_dropped = (~valid_face_mask).sum()
    log.warning(f"Dropping {n_dropped} out-of-bounds face(s) from merged mesh.")
    merged_mesh.update_faces(valid_face_mask)

  try:
    merged_mesh.fix_normals()
  except Exception as e:
    log.warning(f"fix_normals failed on merged mesh, continuing without normal fix: {e}")

  merged_mesh.metadata['name'] = 'mesh_0'
  return merged_mesh

def _connectedComponentLabels(mesh):
  """Label each vertex of a Trimesh with the index of its connected component.

  Returns (component_count, labels) or (0, None) when the mesh has no faces.
  Uses sparse graph connected-components over the mesh's unique edges.
  """
  faces = getattr(mesh, 'faces', None)
  vertices = getattr(mesh, 'vertices', None)
  if faces is None or vertices is None or len(faces) == 0:
    return 0, None

  edges = mesh.edges_unique
  n_vertices = len(vertices)
  graph = csr_matrix(
    (np.ones(len(edges), dtype=np.uint8), (edges[:, 0], edges[:, 1])),
    shape=(n_vertices, n_vertices))
  return connected_components(graph, directed=False)

def _minComponentDistance(points_a, points_b, sample_size=MESH_DISTANCE_SAMPLE_SIZE):
  """Return the minimum distance between two vertex point sets.

  Both sets are randomly subsampled to at most sample_size points (with a fixed
  seed for determinism) so the KD-tree query stays fast on large components.
  Subsampling can only over-estimate the true minimum, which is safe here: it
  makes the check err toward reporting a separation rather than hiding one.
  """
  rng = np.random.default_rng(0)
  def subsample(points):
    if len(points) <= sample_size:
      return points
    idx = rng.choice(len(points), sample_size, replace=False)
    return points[idx]

  a = subsample(points_a)
  b = subsample(points_b)
  distances, _ = cKDTree(b).query(a, k=1)
  return float(distances.min())

def checkMeshConnectivity(mesh, significant_fraction=MESH_SIGNIFICANT_COMPONENT_FRACTION,
                          separation_fraction=MESH_COMPONENT_SEPARATION_FRACTION):
  """Return an error message when a reconstructed mesh contains dominant
  surfaces separated by a real spatial gap, otherwise None.

  The check proceeds in two stages: find the connected components that
  carry a significant share of the mesh, then group those that are spatially
  close (overlapping sheets collapse into one group). More than one group means
  the mesh is genuinely fragmented.

  Args:
    mesh: a trimesh.Trimesh
    significant_fraction: minimum fraction of the mesh's faces a component must
      contain to count as a distinct surface.
    separation_fraction: components whose minimum separation is within this
      fraction of the mesh bounding-box diagonal are treated as one surface.

  Returns:
    A human-readable error string describing the disjoint regions, or None when
    the mesh is a single connected surface.
  """
  n_components, labels = _connectedComponentLabels(mesh)
  if labels is None or n_components <= 1:
    return None

  face_labels = labels[mesh.faces[:, 0]]
  face_counts = np.bincount(face_labels, minlength=n_components)
  total_faces = face_counts.sum()
  if total_faces == 0:
    return None

  significant = [int(c) for c in np.argsort(face_counts)[::-1]
                 if face_counts[c] >= significant_fraction * total_faces]
  if len(significant) <= 1:
    return None

  vertices = np.asarray(mesh.vertices)
  component_points = {c: vertices[labels == c] for c in significant}

  # Group spatially-close components: link two significant components when the
  # minimum distance between them is within separation_fraction of the mesh
  # diagonal. Overlapping-but-unwelded sheets of the same scene collapse into a
  # single group; a component observing a different space stays on its own.
  diagonal = float(np.linalg.norm(vertices.max(axis=0) - vertices.min(axis=0)))
  gap_threshold = separation_fraction * diagonal

  group_of = {c: i for i, c in enumerate(significant)}
  for i in range(len(significant)):
    for j in range(i + 1, len(significant)):
      ci, cj = significant[i], significant[j]
      if group_of[ci] == group_of[cj]:
        continue
      distance = _minComponentDistance(component_points[ci], component_points[cj])
      if distance <= gap_threshold:
        merged, absorbed = group_of[ci], group_of[cj]
        for c in significant:
          if group_of[c] == absorbed:
            group_of[c] = merged

  groups = {}
  for c in significant:
    groups.setdefault(group_of[c], []).append(c)
  if len(groups) <= 1:
    return None

  regions = []
  for members in groups.values():
    pts = np.concatenate([component_points[c] for c in members], axis=0)
    mn = np.round(pts.min(axis=0), 2)
    mx = np.round(pts.max(axis=0), 2)
    pct = 100.0 * sum(face_counts[c] for c in members) / total_faces
    regions.append(
      f"~{pct:.0f}% at x[{mn[0]}, {mx[0]}] y[{mn[1]}, {mx[1]}] z[{mn[2]}, {mx[2]}]")

  return (
    f"The reconstructed mesh is split into {len(groups)} spatially separate "
    "surfaces, which means the cameras do not all observe the same physical "
    "scene. Disjoint regions (share of mesh and bounding box in meters): "
    + "; ".join(regions)
    + ". Ensure every camera shares an overlapping view with the others and "
    "regenerate the mesh.")

def extractMeshFromPointCloud(ply_input, colors=None, voxel_size=0.01, depth=8):
  try:
    from plyfile import PlyData
  except ImportError:
    log.warning("plyfile is not installed, some features may not work.")
    return

  if isinstance(ply_input, str):
    print(f"Loading PLY file: {ply_input}")
    plydata = PlyData.read(ply_input)
    vertex_data = plydata['vertex'].data
    points = np.stack([vertex_data['x'], vertex_data['y'], vertex_data['z']], axis=-1)
    colors = np.stack([
      vertex_data['diffuse_red'],
      vertex_data['diffuse_green'],
      vertex_data['diffuse_blue']
    ], axis=-1).astype(np.float32) / 255.0

  elif isinstance(ply_input, o3d.geometry.PointCloud):
    points = np.asarray(ply_input.points)
    colors = np.asarray(ply_input.colors) if ply_input.has_colors() else None

  elif isinstance(ply_input, np.ndarray):
    points = ply_input
    if colors is None:
      raise ValueError("Colors required when passing NumPy points array.")
  else:
    raise TypeError("ply_input must be a .ply path, numpy array, or Open3D PointCloud.")

  pcd = o3d.geometry.PointCloud()
  pcd.points = o3d.utility.Vector3dVector(points)
  if colors is not None:
    pcd.colors = o3d.utility.Vector3dVector(colors)

  print(f"Original points: {len(pcd.points)}")

  pcd = pcd.voxel_down_sample(voxel_size=voxel_size)
  pcd, _ = pcd.remove_statistical_outlier(nb_neighbors=20, std_ratio=1.5)
  pcd.estimate_normals(search_param=o3d.geometry.KDTreeSearchParamHybrid(radius=0.03, max_nn=100))
  pcd.orient_normals_consistent_tangent_plane(10)

  print("Running Poisson surface reconstruction with sharper detail...")
  mesh, densities = o3d.geometry.TriangleMesh.create_from_point_cloud_poisson(
    pcd, depth=depth, linear_fit=True
  )

  densities = np.asarray(densities)
  density_threshold = np.quantile(densities, 0.02)
  vertices_to_keep = densities > density_threshold
  mesh = mesh.select_by_index(np.where(vertices_to_keep)[0])
  print(f"Mesh after density filtering: {len(mesh.vertices)} vertices")

  mesh.remove_degenerate_triangles()
  mesh.remove_duplicated_triangles()
  mesh.remove_non_manifold_edges()
  mesh.compute_vertex_normals()

  # Optional light sharpening (Taubin)
  mesh = mesh.filter_smooth_taubin(
    number_of_iterations=5,
    lambda_filter=0.5,
    mu=-0.53,
    filter_scope=o3d.geometry.FilterScope.All
  )

  mesh.compute_vertex_normals()
  print("Transferring vertex colors...")
  pcd_tree = o3d.geometry.KDTreeFlann(pcd)
  pcd_colors = np.asarray(pcd.colors)

  mesh.vertex_colors = o3d.utility.Vector3dVector([
    pcd_colors[pcd_tree.search_knn_vector_3d(vertex, 1)[1][0]]
    for vertex in mesh.vertices
  ])

  tri_mesh = trimesh.Trimesh(
    vertices=np.asarray(mesh.vertices),
    faces=np.asarray(mesh.triangles),
    vertex_colors=(np.asarray(mesh.vertex_colors) * 255).astype(np.uint8),
    process=False
  )

  tri_mesh.metadata['name'] = 'mesh_0'

  if isinstance(ply_input, str):
    base, _ = os.path.splitext(ply_input)
    glb_file = base + '.glb'
    tri_mesh.export(glb_file)
    print(f"Export to {glb_file} done.")
    return glb_file
  else:
    return tri_mesh

def getTensorMeshesFromModel(model):
  tensor_tmeshes = []
  for m in model.meshes:
    t_mesh = o3d.t.geometry.TriangleMesh.from_legacy(m.mesh)
    t_mesh.material = materialRecordToMaterial(model.materials[m.material_idx])
    tensor_tmeshes.append(t_mesh)
  return tensor_tmeshes

def extractMeshFromGLB(glb_file, rotation=None):
  """! Generate a triangular mesh from the .glb transformed with rotation
  @param  glb_file  GLB file path
  @param  rotation  rotation in degrees

  @return
  """
  if (not os.path.isfile(glb_file)
      or glb_file.split('/')[-1].split('.')[-1] != "glb"):

    raise FileNotFoundError("Glb file not found.")
  mesh = o3d.io.read_triangle_model(glb_file)
  if len(mesh.meshes) == 0:
    raise ValueError("Loaded mesh is empty or invalid.")

  if len(mesh.meshes) > 1:
    scene = trimesh.load(glb_file)
    merged_mesh = mergeMesh(scene)
    with tempfile.TemporaryDirectory() as tmp_dir:
      merged_glb = os.path.join(tmp_dir, "merged.glb")
      merged_mesh.export(merged_glb)
      mesh = o3d.io.read_triangle_model(merged_glb)

  tensor_mesh = getTensorMeshesFromModel(mesh)

  triangle_mesh = o3d.t.geometry.TriangleMesh.from_legacy(
                                              mesh.meshes[0].mesh)
  # reorient the model so z is up (this will need to be adjusted for different models)
  if rotation is not None:
    m_rot = o3d.geometry.get_rotation_matrix_from_xyz(np.float64([math.radians(rot) for rot in rotation]))
    triangle_mesh.rotate(m_rot, np.array([0, 0, 0]))

  triangle_mesh.material.material_name = mesh.materials[0].shader
  return triangle_mesh, tensor_mesh

def extractMeshFromImage(map_info):
  """! Generate a triangular mesh from Image of the scene.

  @return
  """
  map_image_path = map_info[0]
  scale = map_info[1]
  map_image = o3d.t.io.read_image(map_image_path)
  map_resx = map_image.columns
  map_resy = map_image.rows
  xdim = map_resx / scale
  ydim = map_resy / scale
  zdim = min(xdim, ydim) / MESH_FLATTEN_Z_SCALE
  triangle_mesh = o3d.geometry.TriangleMesh.create_box(xdim,
    ydim,
    zdim,
    create_uv_map=True,
    map_texture_to_each_face=True)
  triangle_mesh.compute_triangle_normals()
  # Adjust position (not needed if cropping fixed).
  triangle_mesh.translate((0, 0, -zdim))
  # Apply texture map.
  triangle_mesh = o3d.t.geometry.TriangleMesh.from_legacy(triangle_mesh)
  triangle_mesh.material.material_name = "defaultLit"
  triangle_mesh.material.texture_maps['albedo'] = map_image
  return triangle_mesh


def extractTriangleMesh(map_info, rotation=None):
  """Generate a triangular mesh from the .glb or Image file and scale
     of the scene.
  """
  if len(map_info) == 1:
    ext = os.path.splitext(map_info[0])[1].lower()[1:]
    if ext == "ply":
      glb_file = extractMeshFromPointCloud(map_info[0])
      map_info[0] = glb_file
    return extractMeshFromGLB(map_info[0], rotation)
  return extractMeshFromImage(map_info), None

def _footprintCornersAtZ0(min_x, min_y, max_x, max_y):
  """! Build the (4,3) footprint corners at z=0 in [SW, SE, NE, NW] order from XY bounds."""
  return np.array([
    [min_x, min_y, 0.0],  # SW
    [max_x, min_y, 0.0],  # SE
    [max_x, max_y, 0.0],  # NE
    [min_x, max_y, 0.0]   # NW
  ])

def getMeshAxisAlignedProjectionToXY(mesh):
  """! Extract the projection of a mesh to Z=0 plane.
  @param mesh: Open3D triangle mesh
  @return: list of the projection corners in Z=0 plane in counterclockwise order
           starting from the origin corner (min_x, min_y): [SW, SE, NE, NW]. This is the
           order documented for Scene.map_corners_lla; calculateTRSLocal2LLAFromSurfacePoints
           also accepts the geographic corners in clockwise order.
  """
  if not isinstance(mesh, o3d.t.geometry.TriangleMesh):
    raise TypeError("Input must be an Open3D TriangleMesh.")

  # Assume 'mesh' is your TriangleMesh object
  bbox = mesh.get_axis_aligned_bounding_box()
  # Get min and max bounds
  min_bound = bbox.min_bound.numpy()  # numpy array [min_x, min_y, min_z]
  max_bound = bbox.max_bound.numpy()  # numpy array [max_x, max_y, max_z]
  return _footprintCornersAtZ0(min_bound[0], min_bound[1], max_bound[0], max_bound[1])

def getPosedMeshFootprint(mesh, rotation, translation, scale=None):
  """! Compute the XY footprint of a posed mesh.
  Applies pose transformation (scale, rotation, translation) to mesh vertices,
  then returns the axis-aligned bounding box in XY at z=0.

  Uses CameraPose._poseToPoseMat with intrinsic XYZ Euler angles (scipy convention).
  Pose application order: scale first, then rotation, then translation.

  @param      mesh            Open3D tensor mesh (o3d.t.geometry.TriangleMesh)
  @param      rotation        Rotation as 3 or 4 values (Euler XYZ deg or quaternion)
  @param      translation     Translation as [tx, ty, tz]
  @param      scale           Scale as [sx, sy, sz] (default [1, 1, 1])
  @return     corners         (4,3) array [SW, SE, NE, NW] at z=0
  """
  # Validate input types
  if not isinstance(mesh, o3d.t.geometry.TriangleMesh):
    raise TypeError("Input mesh must be an Open3D tensor TriangleMesh (o3d.t.geometry.TriangleMesh)")

  # Validate rotation length
  if len(rotation) not in [3, 4]:
    raise ValueError(f"Rotation must be length 3 (Euler XYZ) or 4 (quaternion), got {len(rotation)}")

  # Validate translation length
  if len(translation) != 3:
    raise ValueError(f"Translation must be length 3, got {len(translation)}")

  # Validate scale length
  if scale is None:
    scale = [1.0, 1.0, 1.0]
  if len(scale) != 3:
    raise ValueError(f"Scale must be length 3, got {len(scale)}")

  # Lazy import to avoid circular dependency
  from scene_common.transform import CameraPose

  # Build pose matrix using the same method as scenes
  pose_mat = CameraPose._poseToPoseMat(translation, rotation, scale)

  # The pose matrix is affine (last row [0, 0, 0, 1]), so apply it without homogeneous coords
  vertices = mesh.vertex.positions.numpy()  # (N, 3) array
  transformed_xyz = vertices @ pose_mat[:3, :3].T + pose_mat[:3, 3]

  # Find XY axis-aligned bounding box
  min_x = np.min(transformed_xyz[:, 0])
  max_x = np.max(transformed_xyz[:, 0])
  min_y = np.min(transformed_xyz[:, 1])
  max_y = np.max(transformed_xyz[:, 1])

  return _footprintCornersAtZ0(min_x, min_y, max_x, max_y)

def createRegionMesh(region):
  """
  Create an extruded polygon mesh from region of interest polygon vertices
  """
  import mapbox_earcut as earcut
  roi_pts = createBasePolygon(region.points, region.buffer_size)
  # Create base polygon points
  base_pts = np.array(roi_pts)
  n_points = len(base_pts)

  # 1. Triangulate the 2D polygon using Ear Clipping 👂
  # This algorithm correctly handles concave shapes by "clipping" triangular "ears".
  # The result is a list of vertex indices.
  triangle_indices = earcut.triangulate_float32(base_pts, np.array([n_points]))

  # Reshape the flat list of indices into a (n, 3) array of triangles.
  triangles = np.array(triangle_indices).reshape(-1, 3)

  # 2. Create vertices for the 3D mesh 🧊
  # Bottom vertices (z=0)
  bottom_vertices = np.hstack([base_pts, np.zeros((base_pts.shape[0], 1))])
  # Top vertices (z=height)
  top_vertices = np.hstack([base_pts, np.full((base_pts.shape[0], 1), region.height)])

  # Combine all vertices.
  vertices = np.vstack([bottom_vertices, top_vertices])

  # 3. Create triangular faces for the 3D mesh ✅
  num_vertices_2d = base_pts.shape[0]

  # Faces for the bottom and top caps come from our ear clipping result.
  bottom_triangles = triangles
  top_triangles = triangles + num_vertices_2d

  # Faces for the sides connect corresponding top and bottom vertices.
  side_triangles = []
  for i in range(num_vertices_2d):
    j = (i + 1) % num_vertices_2d  # Get the next vertex, wrapping around.
    side_triangles.append([i, j, i + num_vertices_2d])
    side_triangles.append([j, j + num_vertices_2d, i + num_vertices_2d])

  # Combine all the triangle sets.
  all_triangles = np.vstack([bottom_triangles, top_triangles, np.array(side_triangles)])

  # 4. Create the Open3D TriangleMesh
  mesh = o3d.geometry.TriangleMesh(
      o3d.utility.Vector3dVector(vertices),
      o3d.utility.Vector3iVector(all_triangles)
  )

  # Compute normals for correct shading and lighting.
  mesh.compute_vertex_normals()
  region.mesh = mesh
  return

def createBasePolygon(points, buffer_size):
  from shapely import geometry
  mitre_inflated = None
  base_polygon = geometry.Polygon([(pt.x, pt.y) for pt in points])
  mitre_inflated = base_polygon.buffer(buffer_size, join_style=2)

  roi_pts = None
  # Extract coordinates from inflated polygon
  # Handle both simple and complex polygons during inflation
  if mitre_inflated is not None:
  # For complex polygons with holes
    if hasattr(mitre_inflated, 'geom_type') and mitre_inflated.geom_type == 'MultiPolygon':
    # Take the largest polygon from the multipolygon result
      largest_poly = max(mitre_inflated.geoms, key=lambda g: g.area)
      inflated_coords = list(largest_poly.exterior.coords)
      roi_pts = [[x, y] for x, y in inflated_coords]
    elif hasattr(mitre_inflated, 'exterior'):
    # Single polygon result
      inflated_coords = list(mitre_inflated.exterior.coords)
      roi_pts = [[x, y] for x, y in inflated_coords]
  else:
    roi_pts = [[pt.x, pt.y] for pt in points]
  return roi_pts

def isarray(a):
  return isinstance(a, (list, tuple, np.ndarray))

def createObjectMesh(obj):
  from scipy.spatial.transform import Rotation
  if not (hasattr(obj, 'sceneLoc') and hasattr(obj.sceneLoc, 'asNumpyCartesian')):
    raise ValueError("Object must have a valid 'sceneLoc' attribute with 'asNumpyCartesian' method")

  if not (hasattr(obj, 'size') and isarray(obj.size) and all(isinstance(s, (int, float)) for s in obj.size)):
    raise ValueError("Object must have a valid 'size' attribute (list or array of numbers)")

  if not (hasattr(obj, 'rotation') and isarray(obj.rotation) and len(obj.rotation) == 4):
    raise ValueError("Object must have a valid 'rotation' attribute (quaternion)")

  # Create a basic box mesh
  mesh = o3d.geometry.TriangleMesh.create_box(
    obj.size[0],
    obj.size[1],
    obj.size[2]
  )

  # Center the box at origin
  mesh = mesh.translate(np.array([
    -obj.size[0]/2.0,
    -obj.size[1]/2.0,
    0
  ]))

  # Rotate the box based on quaternion
  try:
    rotation_matrix = Rotation.from_quat(np.array(obj.rotation)).as_matrix()
    mesh = mesh.rotate(
      rotation_matrix,
      center=np.zeros(3)
    )
  except Exception as e:
    raise ValueError(f"Failed to apply rotation: {e}")

  # Translate to final position
  try:
    mesh = mesh.translate(obj.sceneLoc.asNumpyCartesian)
  except Exception as e:
    raise ValueError(f"Failed to translate mesh to sceneLoc: {e}")
  obj.mesh = mesh.compute_vertex_normals()
  return

def triangulate(
  faces: np.ndarray, vertices: np.ndarray = None, backslash: np.ndarray = None
  ) -> np.ndarray:
  """
  Triangulate a polygonal mesh.

  Args:
      faces (np.ndarray): [L, P] polygonal faces
      vertices (np.ndarray, optional): [N, 3] 3-dimensional vertices.
          If given, the triangulation is performed according to the distance
          between vertices. Defaults to None.
      backslash (np.ndarray, optional): [L] boolean array indicating
          how to triangulate the quad faces. Defaults to None.

  Returns:
      (np.ndarray): [L * (P - 2), 3] triangular faces
  """
  if faces.shape[-1] == 3:
    return faces
  P = faces.shape[-1]
  if vertices is not None:
    assert faces.shape[-1] == 4, "now only support quad mesh"
    if backslash is None:
      backslash = np.linalg.norm(
          vertices[faces[:, 0]] - vertices[faces[:, 2]], axis=-1
      ) < np.linalg.norm(vertices[faces[:, 1]] - vertices[faces[:, 3]], axis=-1)
  if backslash is None:
    loop_indice = np.stack(
        [
            np.zeros(P - 2, dtype=int),
            np.arange(1, P - 1, 1, dtype=int),
            np.arange(2, P, 1, dtype=int),
        ],
        axis=1,
    )
    return faces[:, loop_indice].reshape((-1, 3))
  else:
    assert faces.shape[-1] == 4, "now only support quad mesh"
    faces = np.where(
        backslash[:, None],
        faces[:, [0, 1, 2, 0, 2, 3]],
        faces[:, [0, 1, 3, 3, 1, 2]],
    ).reshape((-1, 3))
    return faces

def remove_unreferenced_vertices(
  faces: np.ndarray, *vertice_attrs, return_indices: bool = False
  ) -> Tuple[np.ndarray, ...]:
  """
  Remove unreferenced vertices of a mesh.
  Unreferenced vertices are removed, and the face indices are updated accordingly.

  Args:
      faces (np.ndarray): [T, P] face indices
      *vertice_attrs: vertex attributes

  Returns:
      faces (np.ndarray): [T, P] face indices
      *vertice_attrs: vertex attributes
      indices (np.ndarray, optional): [N] indices of vertices that are kept. Defaults to None.
  """
  P = faces.shape[-1]
  fewer_indices, inv_map = np.unique(faces, return_inverse=True)
  faces = inv_map.astype(np.int32).reshape(-1, P)
  ret = [faces]
  for attr in vertice_attrs:
    ret.append(attr[fewer_indices])
  if return_indices:
    ret.append(fewer_indices)
  return tuple(ret)

def image_mesh(
  *image_attrs: np.ndarray,
  mask: np.ndarray = None,
  tri: bool = False,
  return_indices: bool = False,
  ) -> Tuple[np.ndarray, ...]:
  """
  Get a mesh regarding image pixel uv coordinates as vertices and image grid as faces.

  Args:
      *image_attrs (np.ndarray): image attributes in shape (height, width, [channels])
      mask (np.ndarray, optional): binary mask of shape (height, width), dtype=bool. Defaults to None.

  Returns:
      faces (np.ndarray): faces connecting neighboring pixels. shape (T, 4) if tri is False, else (T, 3)
      *vertex_attrs (np.ndarray): vertex attributes in corresponding order with input image_attrs
      indices (np.ndarray, optional): indices of vertices in the original mesh
  """
  assert (len(image_attrs) > 0) or (mask is not None), (
      "At least one of image_attrs or mask should be provided"
  )
  height, width = next(image_attrs).shape[:2] if mask is None else mask.shape
  assert all(img.shape[:2] == (height, width) for img in image_attrs), (
      "All image_attrs should have the same shape"
  )

  row_faces = np.stack(
      [
          np.arange(0, width - 1, dtype=np.int32),
          np.arange(width, 2 * width - 1, dtype=np.int32),
          np.arange(1 + width, 2 * width, dtype=np.int32),
          np.arange(1, width, dtype=np.int32),
      ],
      axis=1,
  )
  faces = (
      np.arange(0, (height - 1) * width, width, dtype=np.int32)[:, None, None]
      + row_faces[None, :, :]
  ).reshape((-1, 4))
  if mask is None:
    if tri:
      faces = triangulate(faces)
    ret = [faces, *(img.reshape(-1, *img.shape[2:]) for img in image_attrs)]
    if return_indices:
      ret.append(np.arange(height * width, dtype=np.int32))
    return tuple(ret)
  else:
    quad_mask = (
        mask[:-1, :-1] & mask[1:, :-1] & mask[1:, 1:] & mask[:-1, 1:]
    ).ravel()
    faces = faces[quad_mask]
    if tri:
      faces = triangulate(faces)
    return remove_unreferenced_vertices(
        faces,
        *(x.reshape(-1, *x.shape[2:]) for x in image_attrs),
        return_indices=return_indices,
    )
