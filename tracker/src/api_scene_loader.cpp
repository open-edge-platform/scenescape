// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "scene_loader.hpp"

#include "config_loader.hpp"
#include "logger.hpp"
#include "object_class.hpp"
#include "scene_parser.hpp"

#include <fstream>
#include <stdexcept>
#include <string_view>

#include <rapidjson/document.h>
#include <rapidjson/istreamwrapper.h>
#include <rapidjson/schema.h>
#include <rapidjson/stringbuffer.h>

namespace tracker {
namespace detail {

std::string read_file_trimmed(const std::filesystem::path& path) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) {
        throw std::runtime_error("Failed to open file: " + path.string());
    }
    std::string content((std::istreambuf_iterator<char>(ifs)), std::istreambuf_iterator<char>());
    auto end = content.find_last_not_of(" \t\n\r");
    if (end != std::string::npos) {
        content.erase(end + 1);
    }
    return content;
}

void transform_camera_to_schema(rapidjson::Value& camera,
                                rapidjson::Document::AllocatorType& alloc) {
    // Build extrinsics object from flat camera fields
    if (!camera.HasMember("extrinsics")) {
        rapidjson::Value extrinsics(rapidjson::kObjectType);

        if (camera.HasMember("translation") && camera["translation"].IsArray()) {
            rapidjson::Value arr(camera["translation"], alloc);
            extrinsics.AddMember("translation", arr, alloc);
        }
        if (camera.HasMember("rotation") && camera["rotation"].IsArray()) {
            rapidjson::Value arr(camera["rotation"], alloc);
            extrinsics.AddMember("rotation", arr, alloc);
        }
        if (camera.HasMember("scale") && camera["scale"].IsArray()) {
            rapidjson::Value arr(camera["scale"], alloc);
            extrinsics.AddMember("scale", arr, alloc);
        }

        camera.AddMember("extrinsics", extrinsics, alloc);
    }

    // Move distortion inside intrinsics if it's at camera root level
    if (camera.HasMember("distortion") && !camera.HasMember("intrinsics")) {
        rapidjson::Value intrinsics(rapidjson::kObjectType);
        rapidjson::Value dist(camera["distortion"], alloc);
        intrinsics.AddMember("distortion", dist, alloc);
        camera.AddMember("intrinsics", intrinsics, alloc);
    } else if (camera.HasMember("distortion") && camera.HasMember("intrinsics")) {
        if (!camera["intrinsics"].HasMember("distortion")) {
            rapidjson::Value dist(camera["distortion"], alloc);
            camera["intrinsics"].AddMember("distortion", dist, alloc);
        }
    }
}

void transform_api_scenes(rapidjson::Document& doc) {
    auto& alloc = doc.GetAllocator();

    if (!doc.IsArray())
        return;

    for (auto& scene_val : doc.GetArray()) {
        if (scene_val.HasMember("cameras") && scene_val["cameras"].IsArray()) {
            for (auto& cam_val : scene_val["cameras"].GetArray()) {
                transform_camera_to_schema(cam_val, alloc);
            }
        }
    }
}

void attach_child_links(rapidjson::Document& scenes_doc, const std::string& child_rows_json) {
    if (!scenes_doc.IsArray()) {
        return;
    }
    auto& alloc = scenes_doc.GetAllocator();

    // The Manager's own `children` holds nested scene dumps, not the link list the Tracker needs.
    for (auto& scene_val : scenes_doc.GetArray()) {
        if (scene_val.IsObject()) {
            scene_val.RemoveMember("children");
        }
    }
    if (child_rows_json.empty()) {
        return;
    }

    rapidjson::Document rows_doc;
    rows_doc.Parse(child_rows_json.c_str());
    if (rows_doc.HasParseError() || !rows_doc.IsObject() || !rows_doc.HasMember("results") ||
        !rows_doc["results"].IsArray()) {
        LOG_WARN("Manager child scene response is not a results array, ignoring child links");
        return;
    }

    const auto string_member = [](const rapidjson::Value& obj, const char* name) -> const char* {
        return obj.HasMember(name) && obj[name].IsString() ? obj[name].GetString() : nullptr;
    };

    for (const auto& row : rows_doc["results"].GetArray()) {
        if (!row.IsObject()) {
            continue;
        }
        const char* parent_uid = string_member(row, "parent");
        const char* child_uid = string_member(row, "child");
        if (child_uid == nullptr) {
            child_uid = string_member(row, "remote_child_id");
        }
        if (parent_uid == nullptr || child_uid == nullptr) {
            continue;
        }

        for (auto& scene_val : scenes_doc.GetArray()) {
            const char* scene_uid =
                scene_val.IsObject() ? string_member(scene_val, "uid") : nullptr;
            if (scene_uid == nullptr || std::string_view(scene_uid) != parent_uid) {
                continue;
            }

            rapidjson::Value link(rapidjson::kObjectType);
            link.AddMember("uid", rapidjson::Value(child_uid, alloc), alloc);
            if (row.HasMember("retrack") && row["retrack"].IsBool()) {
                link.AddMember("retrack", row["retrack"].GetBool(), alloc);
            }
            if (row.HasMember("transform") && row["transform"].IsObject()) {
                rapidjson::Value transform(rapidjson::kObjectType);
                for (const char* key : {"translation", "rotation", "scale"}) {
                    if (row["transform"].HasMember(key) && row["transform"][key].IsArray()) {
                        rapidjson::Value arr(row["transform"][key], alloc);
                        transform.AddMember(rapidjson::Value(key, alloc), arr, alloc);
                    }
                }
                link.AddMember("transform", transform, alloc);
            }

            if (!scene_val.HasMember("children")) {
                scene_val.AddMember("children", rapidjson::Value(rapidjson::kArrayType), alloc);
            }
            scene_val["children"].PushBack(link, alloc);
            break;
        }
    }
}

std::pair<std::string, std::string> read_auth_file(const std::string& path) {
    std::string content = read_file_trimmed(path);

    rapidjson::Document doc;
    doc.Parse(content.c_str());

    if (doc.HasParseError() || !doc.IsObject()) {
        throw std::runtime_error("Auth file is not valid JSON: " + path);
    }

    if (!doc.HasMember("user") || !doc["user"].IsString()) {
        throw std::runtime_error("Auth file missing 'user' field: " + path);
    }
    if (!doc.HasMember("password") || !doc["password"].IsString()) {
        throw std::runtime_error("Auth file missing 'password' field: " + path);
    }

    return {doc["user"].GetString(), doc["password"].GetString()};
}

rapidjson::Document validate_scenes(const rapidjson::Document& scenes_doc,
                                    const std::filesystem::path& schema_path) {
    if (!scenes_doc.IsArray()) {
        throw std::runtime_error("validate_scenes: input must be a JSON array");
    }

    std::ifstream ifs(schema_path);
    if (!ifs.is_open()) {
        throw std::runtime_error("Failed to open scene schema: " + schema_path.string());
    }

    rapidjson::IStreamWrapper isw(ifs);
    rapidjson::Document schema_doc;
    schema_doc.ParseStream(isw);
    if (schema_doc.HasParseError()) {
        throw std::runtime_error("Failed to parse scene schema: " + schema_path.string());
    }

    rapidjson::SchemaDocument schema(schema_doc);

    rapidjson::Document valid_scenes;
    valid_scenes.SetArray();
    auto& alloc = valid_scenes.GetAllocator();

    int scene_index = 0;
    for (const auto& scene_val : scenes_doc.GetArray()) {
        rapidjson::SchemaValidator validator(schema);
        if (!scene_val.Accept(validator)) {
            rapidjson::StringBuffer sb;
            validator.GetInvalidSchemaPointer().StringifyUriFragment(sb);

            std::string scene_id = "index " + std::to_string(scene_index);
            if (scene_val.HasMember("name") && scene_val["name"].IsString()) {
                scene_id = "'" + std::string(scene_val["name"].GetString()) + "'";
            }

            LOG_WARN("Skipping scene {} — validation failed at: {}, keyword: {}", scene_id,
                     sb.GetString(), validator.GetInvalidSchemaKeyword());
        } else {
            rapidjson::Value scene_copy(scene_val, alloc);
            valid_scenes.PushBack(scene_copy, alloc);
        }
        ++scene_index;
    }

    return valid_scenes;
}

} // namespace detail

namespace {

class ApiSceneLoader : public ISceneLoader {
public:
    ApiSceneLoader(ManagerConfig manager_config, std::filesystem::path schema_dir,
                   ManagerClientFactory client_factory)
        : manager_config_(std::move(manager_config)), schema_dir_(std::move(schema_dir)),
          client_factory_(std::move(client_factory)) {}

    std::vector<Scene> load() override {
        // Read credentials from auth file
        auto [username, password] = detail::read_auth_file(manager_config_.auth_path);

        // Authenticate and fetch scenes
        auto client = client_factory_(manager_config_);
        client->authenticate(username, password);
        std::string response_body = client->fetchScenes();

        // Parse the API response
        rapidjson::Document response_doc;
        response_doc.Parse(response_body.c_str());
        if (response_doc.HasParseError()) {
            throw std::runtime_error("Failed to parse Manager API response at offset " +
                                     std::to_string(response_doc.GetErrorOffset()));
        }

        if (!response_doc.IsObject() || !response_doc.HasMember("results") ||
            !response_doc["results"].IsArray()) {
            throw std::runtime_error("Manager API response missing 'results' array");
        }

        // Extract results array into a new document for transformation
        rapidjson::Document scenes_doc;
        scenes_doc.SetArray();
        auto& alloc = scenes_doc.GetAllocator();
        for (const auto& scene_val : response_doc["results"].GetArray()) {
            rapidjson::Value scene_copy(scene_val, alloc);
            scenes_doc.PushBack(scene_copy, alloc);
        }

        // Transform flat API format -> nested schema format
        detail::transform_api_scenes(scenes_doc);

        // Load object-class assets before scene validation so projection settings are
        // available even when some scenes are skipped. Soft-fail if assets are missing.
        try {
            object_classes_ = parseObjectClassesFromAssets(client->fetchAssets());
            LOG_INFO("Loaded {} object classes from Manager assets", object_classes_.size());
        } catch (const std::exception& e) {
            object_classes_.clear();
            LOG_WARN("Failed to load Manager assets (using TYPE_1 defaults): {}", e.what());
        }

        // Child links come from a separate endpoint. Soft-fail like assets: without them the
        // scenes still track their own cameras. The response is never logged (credentials).
        std::string child_rows;
        try {
            child_rows = client->fetchChildScenes();
        } catch (const std::exception& e) {
            LOG_WARN("Failed to load child scene links (hierarchy disabled): {}", e.what());
        }
        detail::attach_child_links(scenes_doc, child_rows);

        // Validate each scene against scene.schema.json (skips invalid scenes with warning)
        auto scene_schema_path = schema_dir_ / "scene.schema.json";
        auto valid_scenes = detail::validate_scenes(scenes_doc, scene_schema_path);

        // Parse validated scenes into structs
        std::vector<Scene> scenes;
        for (const auto& scene_val : valid_scenes.GetArray()) {
            scenes.push_back(detail::parse_scene(scene_val));
        }

        LOG_INFO("Loaded {} scenes from Manager API", scenes.size());
        return scenes;
    }

    [[nodiscard]] const ObjectClassMap& objectClasses() const override { return object_classes_; }

private:
    ManagerConfig manager_config_;
    std::filesystem::path schema_dir_;
    ManagerClientFactory client_factory_;
    ObjectClassMap object_classes_;
};

} // namespace

std::unique_ptr<ISceneLoader> create_api_scene_loader(const ManagerConfig& manager_config,
                                                      const std::filesystem::path& schema_dir,
                                                      ManagerClientFactory client_factory) {
    return std::make_unique<ApiSceneLoader>(manager_config, schema_dir, std::move(client_factory));
}

} // namespace tracker
