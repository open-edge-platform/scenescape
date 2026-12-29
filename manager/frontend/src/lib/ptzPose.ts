// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Display-only consumer logic for Positioning PTZ `pose_context` messages.
 * Port of the legacy manager/static/js/ptzpose.js; the rules and constants
 * are unchanged. The live pose is never persisted.
 */

import { Euler, Matrix4, Object3D, Vector3 } from "three";

/** Browser clock is not NTP-disciplined like Positioning; allowed skew on expiry. */
export const PTZ_CLOCK_SKEW_TOLERANCE_MS = 2000;
/** Frame timestamps lack camera encode/stream latency; margin after a stop. */
export const PTZ_VIDEO_LATENCY_MS = 500;
/** Below this angle from home, image points are used as stored. */
export const PTZ_HOME_ANGLE_TOLERANCE_RAD = 1e-3;
export const PTZ_MATRIX_TOLERANCE = 1e-6;
/** Positioning payload cap (docs/design/positioning-ptz-contracts.md). */
export const PTZ_MAX_PAYLOAD_CHARS = 4096;

const UNDISTORT_ITERATIONS = 50;
const UNDISTORT_TOLERANCE = 1e-9;
const RIGID_TOLERANCE = 1e-3;

export const PTZ_AWAY_MESSAGE =
  "Move the PTZ camera to its home position and wait until it stops. " +
  "Calibration and pose are stored for the home position.";

/** Row-major 4x4 `scene_from_camera` matrix (y-down camera convention). */
export type PTZMatrixRows = number[][];

export type PTZMotionState = "stationary" | "slewing" | "settling" | "unknown";

const MOTION_STATES: readonly string[] = [
  "stationary",
  "slewing",
  "settling",
  "unknown",
];

/** Validated subset of a `pose_context` payload. */
export interface PTZPoseMsg {
  timestamp: string;
  validUntil: string;
  valid: boolean;
  motionState: PTZMotionState;
  calibrationVersion: string;
  /** Present when `valid` is true. */
  pose: {
    frameId: string;
    transformDirection: string;
    matrixLayout: string;
    rows: PTZMatrixRows;
  } | null;
}

export type PTZPoseState =
  /** No usable message: the stored home pose is shown. */
  | { kind: "none" }
  /** Valid pose past its `valid_until`, on receipt or while shown. */
  | { kind: "expired" }
  | { kind: "moving" }
  /** Positioning cannot tell where the stopped camera points. */
  | { kind: "unknown" }
  | {
      kind: "stationary";
      rows: PTZMatrixRows;
      /** three.js (y-up) camera matrix of `rows`. */
      matrix: Matrix4;
      timestamp: string;
      validUntil: string;
    };

/** Stored home pose (REST `pose_matrix`): loading and unavailable differ. */
export type PTZHome =
  | { status: "loading" }
  | { status: "unavailable" }
  | { status: "ready"; rows: PTZMatrixRows };

export interface PTZPoseScope {
  sceneId: string;
  calibrationVersion: string;
}

/* ------------------------------------------------------------------ */
/* Parsing (untrusted MQTT payload)                                    */
/* ------------------------------------------------------------------ */

function boundedString(v: unknown, max: number): string | null {
  return typeof v === "string" && v.length > 0 && v.length <= max ? v : null;
}

/** A 4x4 array of finite numbers, or null. */
export function parsePTZMatrixRows(v: unknown): PTZMatrixRows | null {
  if (!Array.isArray(v) || v.length !== 4) {
    return null;
  }
  const rows: PTZMatrixRows = [];
  for (const row of v) {
    if (
      !Array.isArray(row) ||
      row.length !== 4 ||
      !row.every((x) => typeof x === "number" && Number.isFinite(x))
    ) {
      return null;
    }
    rows.push(row.slice());
  }
  return rows;
}

/** Last row [0,0,0,1] and an orthonormal, right-handed rotation block. */
function isRigidTransform(rows: PTZMatrixRows): boolean {
  const [r0, r1, r2, last] = rows;
  const near = (a: number, b: number) => Math.abs(a - b) <= RIGID_TOLERANCE;
  if (!near(last[0], 0) || !near(last[1], 0) || !near(last[2], 0)) {
    return false;
  }
  if (!near(last[3], 1)) {
    return false;
  }
  const dot = (a: number[], b: number[]) =>
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a: number[], b: number[]) => [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
  return (
    near(dot(r0, r0), 1) &&
    near(dot(r1, r1), 1) &&
    near(dot(r2, r2), 1) &&
    near(dot(r0, r1), 0) &&
    near(dot(r0, r2), 0) &&
    near(dot(r1, r2), 0) &&
    near(dot(r0, cross(r1, r2)), 1)
  );
}

function parsePose(v: unknown): PTZPoseMsg["pose"] {
  if (typeof v !== "object" || v === null) {
    return null;
  }
  const p = v as Record<string, unknown>;
  const frameId = boundedString(p.frame_id, 256);
  const transformDirection = boundedString(p.transform_direction, 64);
  const matrixLayout = boundedString(p.matrix_layout, 64);
  const rows = parsePTZMatrixRows(p.matrix_4x4);
  if (!frameId || !transformDirection || !matrixLayout) {
    return null;
  }
  if (!rows || !isRigidTransform(rows)) {
    return null;
  }
  return { frameId, transformDirection, matrixLayout, rows };
}

/** Validate a decoded payload; null when it is not a well-formed pose_context. */
export function parsePTZPose(raw: unknown): PTZPoseMsg | null {
  if (typeof raw !== "object" || raw === null) {
    return null;
  }
  const m = raw as Record<string, unknown>;
  const timestamp = boundedString(m.timestamp, 64);
  const validUntil = boundedString(m.valid_until, 64);
  const calibrationVersion = boundedString(m.calibration_version, 128);
  if (!timestamp || !validUntil || !calibrationVersion) {
    return null;
  }
  if (
    typeof m.valid !== "boolean" ||
    !MOTION_STATES.includes(m.motion_state as string)
  ) {
    return null;
  }
  const pose = m.valid ? parsePose(m.pose) : null;
  if (m.valid && !pose) {
    return null;
  }
  return {
    timestamp,
    validUntil,
    valid: m.valid,
    motionState: m.motion_state as PTZMotionState,
    calibrationVersion,
    pose,
  };
}

/* ------------------------------------------------------------------ */
/* Pose state                                                          */
/* ------------------------------------------------------------------ */

/** Lifetime of a pose (valid_until - timestamp) in ms; 0 when unusable. */
export function ptzPoseLifetimeMs(
  msg: Pick<PTZPoseMsg, "timestamp" | "validUntil">,
): number {
  const lifetime = Date.parse(msg.validUntil) - Date.parse(msg.timestamp);
  return Number.isFinite(lifetime) && lifetime > 0 ? lifetime : 0;
}

/** Past its exclusive valid_until on receipt (e.g. a stale retained pose). */
export function isPTZPoseExpired(
  msg: Pick<PTZPoseMsg, "timestamp" | "validUntil">,
  now: number = Date.now(),
): boolean {
  if (ptzPoseLifetimeMs(msg) === 0) {
    return true;
  }
  return now - PTZ_CLOCK_SKEW_TOLERANCE_MS >= Date.parse(msg.validUntil);
}

/** Moving and settling cameras count as away from home. */
export function isPTZMoving(msg: Pick<PTZPoseMsg, "motionState">): boolean {
  return msg.motionState === "slewing" || msg.motionState === "settling";
}

/**
 * Positioning reports a stopped camera with an invalid pose (for example
 * backlash_unknown). Views show the home pose, but the camera may point
 * anywhere, so it must not count as being at home.
 */
export function isPTZPositionUnknown(
  msg: Pick<PTZPoseMsg, "valid" | "motionState">,
): boolean {
  return !msg.valid && !isPTZMoving(msg);
}

/**
 * Converts a row-major scene_from_camera matrix (y-down camera, as in
 * pose_context and the Manager pose_matrix) into a three.js (y-up) camera
 * matrix. Null when malformed.
 */
export function sceneFromCameraToCameraMatrix(
  rows: PTZMatrixRows,
): Matrix4 | null {
  const checked = parsePTZMatrixRows(rows);
  if (!checked) {
    return null;
  }
  const camera = new Object3D();
  new Matrix4()
    .fromArray(checked.flat())
    .transpose()
    .decompose(camera.position, camera.quaternion, camera.scale);
  camera.rotateY(Math.PI);
  camera.rotateZ(Math.PI);
  camera.updateMatrix();
  return camera.matrix;
}

/** Whether a message is a live pose for this camera, and what it says. */
export function classifyPTZPose(
  msg: PTZPoseMsg,
  scope: PTZPoseScope,
  now: number = Date.now(),
): PTZPoseState {
  if (isPTZMoving(msg)) {
    return { kind: "moving" };
  }
  if (isPTZPositionUnknown(msg)) {
    return { kind: "unknown" };
  }
  if (
    msg.motionState !== "stationary" ||
    msg.calibrationVersion !== scope.calibrationVersion
  ) {
    return { kind: "none" };
  }
  if (isPTZPoseExpired(msg, now)) {
    return { kind: "expired" };
  }
  const pose = msg.pose;
  if (
    !pose ||
    pose.frameId !== `scene:${scope.sceneId}` ||
    pose.transformDirection !== "scene_from_camera" ||
    pose.matrixLayout !== "row_major"
  ) {
    return { kind: "none" };
  }
  const matrix = sceneFromCameraToCameraMatrix(pose.rows);
  if (!matrix) {
    return { kind: "none" };
  }
  return {
    kind: "stationary",
    rows: pose.rows,
    matrix,
    timestamp: msg.timestamp,
    validUntil: msg.validUntil,
  };
}

/** Pose the views draw: live when stationary, hidden when moving, else home. */
export function ptzDisplayRows(
  state: PTZPoseState,
  home: PTZHome,
): PTZMatrixRows | null {
  if (state.kind === "stationary") {
    return state.rows;
  }
  if (state.kind === "moving") {
    return null;
  }
  return home.status === "ready" ? home.rows : null;
}

export function ptzMatricesClose(
  a: Matrix4 | null,
  b: Matrix4 | null,
): boolean {
  return (
    a !== null &&
    b !== null &&
    a.elements.every(
      (value, i) => Math.abs(value - b.elements[i]) <= PTZ_MATRIX_TOLERANCE,
    )
  );
}

export function ptzRowsClose(
  a: PTZMatrixRows | null,
  b: PTZMatrixRows | null,
): boolean {
  return (
    a !== null &&
    b !== null &&
    a.every((row, i) =>
      row.every((v, j) => Math.abs(v - b[i][j]) <= PTZ_MATRIX_TOLERANCE),
    )
  );
}

/**
 * Calibration pose carried along with the camera's move away from home:
 * P * H^-1 * L (scene_from_camera), so a newly fitted home calibration stays
 * visible while the camera is panned or tilted.
 */
export function ptzOffsetPose(
  calibration: {
    position: readonly number[];
    restRotation: readonly number[];
  },
  home: PTZMatrixRows,
  live: PTZMatrixRows,
): {
  position: [number, number, number];
  restRotation: [number, number, number];
} {
  const rad = (d: number) => (d * Math.PI) / 180;
  const rowsMatrix = (rows: PTZMatrixRows) =>
    new Matrix4().fromArray(rows.flat()).transpose();
  const pose = new Matrix4()
    .makeRotationFromEuler(
      new Euler(
        rad(calibration.restRotation[0]),
        rad(calibration.restRotation[1]),
        rad(calibration.restRotation[2]),
        "XYZ",
      ),
    )
    .setPosition(
      calibration.position[0],
      calibration.position[1],
      calibration.position[2],
    );
  const moved = pose
    .multiply(rowsMatrix(home).invert())
    .multiply(rowsMatrix(live));
  const euler = new Euler().setFromRotationMatrix(moved, "XYZ");
  const at = new Vector3().setFromMatrixPosition(moved);
  const deg = (r: number) => (r * 180) / Math.PI;
  return {
    position: [at.x, at.y, at.z],
    restRotation: [deg(euler.x), deg(euler.y), deg(euler.z)],
  };
}

/**
 * Calibration points are stored in the home-pose image. Hidden while the
 * camera moves, the home pose loads, or the shown frame predates the pose;
 * mapped into the live image while the camera is away from home.
 */
export function ptzFeedPoints(
  live:
    | {
        state: PTZPoseState;
        home: PTZHome;
        gate: PTZFrameGate;
      }
    | undefined,
  optics: {
    fx: number;
    fy: number;
    cx: number;
    cy: number;
    k1: number;
    k2: number;
    p1: number;
    p2: number;
    k3: number;
  } | null,
  frame: { timestamp?: string; generation?: number },
): { visible: boolean; map: PTZPointMapper | null } {
  if (!live) {
    return { visible: true, map: null };
  }
  const { state, home, gate } = live;
  if (
    state.kind === "moving" ||
    home.status === "loading" ||
    !frameGateAccepts(gate, frame.timestamp, frame.generation)
  ) {
    return { visible: false, map: null };
  }
  if (state.kind !== "stationary" || home.status !== "ready" || !optics) {
    return { visible: true, map: null };
  }
  return {
    visible: true,
    map: createPTZPointMapper(
      home.rows,
      state.rows,
      [optics.fx, optics.fy, optics.cx, optics.cy],
      [optics.k1, optics.k2, optics.p1, optics.p2, optics.k3],
    ),
  };
}

/* ------------------------------------------------------------------ */
/* Frame gate                                                          */
/* ------------------------------------------------------------------ */

/**
 * Decides which camera frames may be projected with the current PTZ pose.
 * Frames are rejected while the camera moves, and after an observed move
 * until one is captured PTZ_VIDEO_LATENCY_MS after the first stationary
 * pose. The generation changes whenever the displayed pose changes, so
 * asynchronous work started for an earlier pose is rejected on completion.
 */
export interface PTZFrameGate {
  generation: number;
  notBefore: number;
  motionSeen: boolean;
  stationary: boolean;
}

export const INITIAL_FRAME_GATE: PTZFrameGate = {
  generation: 0,
  notBefore: -Infinity,
  motionSeen: false,
  stationary: false,
};

export function updateFrameGate(
  gate: PTZFrameGate,
  state: PTZPoseState,
): PTZFrameGate {
  if (state.kind === "moving") {
    return {
      ...gate,
      motionSeen: true,
      stationary: false,
      notBefore: Infinity,
    };
  }
  if (state.kind !== "stationary") {
    // No live pose: the stored home pose is shown as for other cameras.
    return { ...gate, stationary: false, notBefore: -Infinity };
  }
  if (gate.stationary) {
    return gate;
  }
  const poseTime = Date.parse(state.timestamp);
  return {
    ...gate,
    notBefore:
      gate.motionSeen && Number.isFinite(poseTime)
        ? poseTime + PTZ_VIDEO_LATENCY_MS
        : -Infinity,
    motionSeen: false,
    stationary: true,
  };
}

export function invalidateFrameGate(gate: PTZFrameGate): PTZFrameGate {
  return { ...gate, generation: gate.generation + 1 };
}

/**
 * @param frameTimestamp Acquisition timestamp of the frame.
 * @param generation Generation captured when the frame arrived.
 */
export function frameGateAccepts(
  gate: PTZFrameGate,
  frameTimestamp: string | undefined,
  generation: number = gate.generation,
): boolean {
  if (generation !== gate.generation || gate.notBefore === Infinity) {
    return false;
  }
  if (gate.notBefore === -Infinity) {
    return true;
  }
  const frameTime = Date.parse(frameTimestamp ?? "");
  return !Number.isFinite(frameTime) || frameTime >= gate.notBefore;
}

/* ------------------------------------------------------------------ */
/* Home pose and point mapping                                         */
/* ------------------------------------------------------------------ */

const rotationBlock = (m: PTZMatrixRows) =>
  m.slice(0, 3).map((r) => r.slice(0, 3));

/** R_live^T * R_home maps home camera rays into the live camera. */
function relativeRotation(
  home: PTZMatrixRows,
  live: PTZMatrixRows,
): number[][] {
  const h = rotationBlock(home);
  const l = rotationBlock(live);
  return [0, 1, 2].map((i) =>
    [0, 1, 2].map((j) => [0, 1, 2].reduce((s, k) => s + l[k][i] * h[k][j], 0)),
  );
}

/** Whether the live pose is rotated away from the stored home pose. */
export function isPTZAwayFromHomePose(
  home: PTZMatrixRows,
  live: PTZMatrixRows,
): boolean {
  const r = relativeRotation(home, live);
  const cosAngle = (r[0][0] + r[1][1] + r[2][2] - 1) / 2;
  return cosAngle < Math.cos(PTZ_HOME_ANGLE_TOLERANCE_RAD);
}

/**
 * Calibration and pose are stored for the home pose: moving, unknown, and
 * rotated-away cameras block Auto Calibrate and Save.
 */
export function isPTZAway(state: PTZPoseState, home: PTZHome): boolean {
  if (state.kind === "moving" || state.kind === "unknown") {
    return true;
  }
  if (state.kind !== "stationary" || home.status !== "ready") {
    return false;
  }
  return isPTZAwayFromHomePose(home.rows, state.rows);
}

export function ptzStatusLabel(state: PTZPoseState, home: PTZHome): string {
  switch (state.kind) {
    case "moving":
      return "Moving";
    case "unknown":
      return "Position unknown";
    case "stationary":
      return isPTZAway(state, home) ? "Away from home" : "At home";
    default:
      return "No live pose";
  }
}

/** Position and REST XYZ euler degrees (the camera row's `rotation`) of a pose. */
export function ptzRowsToRestPose(rows: PTZMatrixRows): {
  position: [number, number, number];
  restRotation: [number, number, number];
} {
  const euler = new Euler().setFromRotationMatrix(
    new Matrix4().fromArray(rows.flat()).transpose(),
    "XYZ",
  );
  const deg = (r: number) => (r * 180) / Math.PI;
  return {
    position: [rows[0][3], rows[1][3], rows[2][3]],
    restRotation: [deg(euler.x), deg(euler.y), deg(euler.z)],
  };
}

type Distortion = readonly number[];

// OpenCV model with [k1, k2, p1, p2, k3] on normalized coordinates.
function distortNormalized(
  [x, y]: [number, number],
  [k1, k2, p1, p2, k3]: Distortion,
): [number, number] {
  const r2 = x * x + y * y;
  const radial = 1 + r2 * (k1 + r2 * (k2 + r2 * k3));
  return [
    x * radial + 2 * p1 * x * y + p2 * (r2 + 2 * x * x),
    y * radial + p1 * (r2 + 2 * y * y) + 2 * p2 * x * y,
  ];
}

// Inverse of distortNormalized by Newton's method; null if it does not converge.
function undistortNormalized(
  distorted: [number, number],
  distortion: Distortion,
): [number, number] | null {
  const [k1, k2, p1, p2, k3] = distortion;
  let [x, y] = distorted;
  for (let i = 0; i < UNDISTORT_ITERATIONS; i++) {
    const [dx, dy] = distortNormalized([x, y], distortion);
    const ex = dx - distorted[0];
    const ey = dy - distorted[1];
    if (Math.hypot(ex, ey) <= UNDISTORT_TOLERANCE) {
      return [x, y];
    }
    const r2 = x * x + y * y;
    const radial = 1 + r2 * (k1 + r2 * (k2 + r2 * k3));
    const dRadial = k1 + r2 * (2 * k2 + 3 * k3 * r2);
    const jxx = radial + 2 * x * x * dRadial + 2 * p1 * y + 6 * p2 * x;
    const jxy = 2 * x * y * dRadial + 2 * p1 * x + 2 * p2 * y;
    const jyy = radial + 2 * y * y * dRadial + 6 * p1 * y + 2 * p2 * x;
    const det = jxx * jyy - jxy * jxy;
    if (!Number.isFinite(det) || Math.abs(det) < 1e-12) {
      return null;
    }
    x -= (jyy * ex - jxy * ey) / det;
    y -= (jxx * ey - jxy * ex) / det;
  }
  return null;
}

export type PTZPointMapper = (x: number, y: number) => [number, number] | null;

/**
 * Display-only mapping of image points placed at the home pose into the image
 * at the live pose. Pan/tilt only rotates the camera, so a point is
 * undistorted, rotated by R_live^T * R_home, and distorted again.
 * @param intrinsics [fx, fy, cx, cy] in pixels.
 * @param distortion [k1, k2, p1, p2, k3].
 * @returns A mapper that returns null for points not visible, or null when
 * the camera is at its home pose.
 */
export function createPTZPointMapper(
  home: PTZMatrixRows,
  live: PTZMatrixRows,
  intrinsics: readonly number[],
  distortion: readonly number[],
): PTZPointMapper | null {
  if (!isPTZAwayFromHomePose(home, live)) {
    return null;
  }
  const relative = relativeRotation(home, live);
  const [fx, fy, cx, cy] = intrinsics.map(Number);
  const coefficients = [0, 1, 2, 3, 4].map((i) => Number(distortion[i]) || 0);
  return (x, y) => {
    const ray = undistortNormalized(
      [(x - cx) / fx, (y - cy) / fy],
      coefficients,
    );
    if (ray === null) {
      return null;
    }
    const rotated = relative.map(
      (row) => row[0] * ray[0] + row[1] * ray[1] + row[2],
    );
    if (!(rotated[2] > 0)) {
      return null;
    }
    const normalized: [number, number] = [
      rotated[0] / rotated[2],
      rotated[1] / rotated[2],
    ];
    const distorted = distortNormalized(normalized, coefficients);
    // Outside the model's valid range distortion folds back; such points are hidden.
    const roundTrip = undistortNormalized(distorted, coefficients);
    if (
      roundTrip === null ||
      Math.hypot(roundTrip[0] - normalized[0], roundTrip[1] - normalized[1]) >
        1e-6
    ) {
      return null;
    }
    return [fx * distorted[0] + cx, fy * distorted[1] + cy];
  };
}
