// SPDX-FileCopyrightText: 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#include "config_loader.hpp"
#include "logger.hpp"
#include "scene_loader.hpp"
#include "scene_parser.hpp"

#include "utils/mock_manager_rest_client.hpp"

#include <filesystem>
#include <fstream>
#include <gtest/gtest.h>
#include <stdexcept>

namespace tracker {
namespace {

using ::testing::_;
using ::testing::Return;
using ::testing::Throw;

// ---------------------------------------------------------------------------
// RAII temp file helper
// ---------------------------------------------------------------------------
class TempFile {
public:
    TempFile(const std::string& content, const std::string& suffix = ".json") {
        path_ = std::filesystem::temp_directory_path() /
                ("api_test_" + std::to_string(counter_++) + suffix);
        std::ofstream ofs(path_);
        ofs << content;
    }

    ~TempFile() { std::filesystem::remove(path_); }

    const std::filesystem::path& path() const { return path_; }

private:
    std::filesystem::path path_;
    static inline int counter_ = 0;
};

// ---------------------------------------------------------------------------
// Helper: create a mock client factory returning a pre-configured mock
// ---------------------------------------------------------------------------
ManagerClientFactory make_mock_factory(
    const std::string& scenes_response,
    const std::string& assets_response = R"({"count":0,"next":null,"previous":null,"results":[]})",
    const std::string& child_response = "") {
    return [scenes_response, assets_response,
            child_response](const ManagerConfig&) -> std::unique_ptr<IManagerRestClient> {
        auto mock = std::make_unique<test::MockManagerRestClient>();
        EXPECT_CALL(*mock, authenticate(_, _)).Times(1);
        EXPECT_CALL(*mock, fetchScenes()).WillOnce(Return(scenes_response));
        // May be skipped when scene JSON parsing fails before assets are requested.
        EXPECT_CALL(*mock, fetchAssets())
            .Times(::testing::AnyNumber())
            .WillRepeatedly(Return(assets_response));
        EXPECT_CALL(*mock, fetchChildScenes())
            .Times(::testing::AnyNumber())
            .WillRepeatedly(Return(child_response));
        return mock;
    };
}

// ---------------------------------------------------------------------------
// Factory-level tests for create_scene_loader with SceneSource::Api
// ---------------------------------------------------------------------------

TEST(ApiSceneLoaderTest, FactoryRequiresManagerConfig) {
    ScenesConfig config;
    config.source = SceneSource::Api;

    // No manager config provided -> should throw
    EXPECT_THROW(create_scene_loader(config, "/tmp", std::nullopt, "/tmp"), std::runtime_error);
}

TEST(ApiSceneLoaderTest, FactoryRequiresSchemaDir) {
    ScenesConfig config;
    config.source = SceneSource::Api;

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = "/tmp/nonexistent-auth.json";

    // Empty schema_dir -> should throw with clear message
    EXPECT_THROW(create_scene_loader(config, "/tmp", mgr, ""), std::runtime_error);
}

TEST(ApiSceneLoaderTest, FactoryCreatesLoaderWithManagerConfig) {
    ScenesConfig config;
    config.source = SceneSource::Api;

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = "/tmp/nonexistent-auth.json";

    // Should return a valid loader (auth file doesn't need to exist yet)
    auto loader = create_scene_loader(config, "/tmp", mgr, "/tmp");
    ASSERT_NE(loader, nullptr);
}

TEST(ApiSceneLoaderTest, LoadFailsWithInvalidAuthFile) {
    ScenesConfig config;
    config.source = SceneSource::Api;

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = "/tmp/nonexistent-auth-file.json";

    auto loader = create_scene_loader(config, "/tmp", mgr, "/tmp");
    EXPECT_THROW(loader->load(), std::runtime_error);
}

TEST(ApiSceneLoaderTest, LoadFailsWithMalformedAuthFile) {
    TempFile auth_file("not valid json");

    ScenesConfig config;
    config.source = SceneSource::Api;

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = auth_file.path().string();

    auto loader = create_scene_loader(config, "/tmp", mgr, "/tmp");
    EXPECT_THROW(loader->load(), std::runtime_error);
}

TEST(ApiSceneLoaderTest, LoadFailsWithMissingUserField) {
    TempFile auth_file(R"({"password": "pass123"})");

    ScenesConfig config;
    config.source = SceneSource::Api;

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = auth_file.path().string();

    auto loader = create_scene_loader(config, "/tmp", mgr, "/tmp");
    EXPECT_THROW(loader->load(), std::runtime_error);
}

TEST(ApiSceneLoaderTest, LoadFailsWithMissingPasswordField) {
    TempFile auth_file(R"({"user": "admin"})");

    ScenesConfig config;
    config.source = SceneSource::Api;

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = auth_file.path().string();

    auto loader = create_scene_loader(config, "/tmp", mgr, "/tmp");
    EXPECT_THROW(loader->load(), std::runtime_error);
}

// ---------------------------------------------------------------------------
// File-mode factory tests (regression)
// ---------------------------------------------------------------------------

TEST(ApiSceneLoaderTest, FileSourceStillWorksWithDefaultParams) {
    ScenesConfig config;
    config.source = SceneSource::File;
    config.file_path = "/nonexistent/scenes.json";

    auto loader = create_scene_loader(config, "/tmp");
    ASSERT_NE(loader, nullptr);
    // Should throw because file doesn't exist (not because of factory issues)
    EXPECT_THROW(loader->load(), std::runtime_error);
}

TEST(ApiSceneLoaderTest, FileSourceMissingFilePathThrows) {
    ScenesConfig config;
    config.source = SceneSource::File;

    EXPECT_THROW(create_scene_loader(config, "/tmp"), std::runtime_error);
}

// ---------------------------------------------------------------------------
// detail::read_auth_file tests
// ---------------------------------------------------------------------------

TEST(ReadAuthFileTest, ValidAuthFile) {
    TempFile auth_file(R"({"user": "admin", "password": "secret123"})");
    auto [user, pass] = detail::read_auth_file(auth_file.path().string());
    EXPECT_EQ(user, "admin");
    EXPECT_EQ(pass, "secret123");
}

TEST(ReadAuthFileTest, MissingFileThrows) {
    EXPECT_THROW(detail::read_auth_file("/nonexistent/auth.json"), std::runtime_error);
}

TEST(ReadAuthFileTest, InvalidJsonThrows) {
    TempFile auth_file("{not json");
    EXPECT_THROW(detail::read_auth_file(auth_file.path().string()), std::runtime_error);
}

TEST(ReadAuthFileTest, MissingUserFieldThrows) {
    TempFile auth_file(R"({"password": "pass"})");
    EXPECT_THROW(detail::read_auth_file(auth_file.path().string()), std::runtime_error);
}

TEST(ReadAuthFileTest, MissingPasswordFieldThrows) {
    TempFile auth_file(R"({"user": "admin"})");
    EXPECT_THROW(detail::read_auth_file(auth_file.path().string()), std::runtime_error);
}

TEST(ReadAuthFileTest, NonStringUserThrows) {
    TempFile auth_file(R"({"user": 123, "password": "pass"})");
    EXPECT_THROW(detail::read_auth_file(auth_file.path().string()), std::runtime_error);
}

TEST(ReadAuthFileTest, NonStringPasswordThrows) {
    TempFile auth_file(R"({"user": "admin", "password": true})");
    EXPECT_THROW(detail::read_auth_file(auth_file.path().string()), std::runtime_error);
}

TEST(ReadAuthFileTest, AuthFileWithWhitespace) {
    TempFile auth_file(R"({"user": "admin", "password": "pass123"}   
)");
    auto [user, pass] = detail::read_auth_file(auth_file.path().string());
    EXPECT_EQ(user, "admin");
    EXPECT_EQ(pass, "pass123");
}

// ---------------------------------------------------------------------------
// detail::transform_camera_to_schema tests
// ---------------------------------------------------------------------------

TEST(TransformCameraTest, FlatFieldsToNestedExtrinsics) {
    const char* json = R"({
        "uid": "cam1", "name": "cam1",
        "translation": [1.0, 2.0, 3.0],
        "rotation": [10.0, 20.0, 30.0],
        "scale": [1.0, 1.0, 1.0]
    })";
    rapidjson::Document doc;
    doc.Parse(json);
    auto& alloc = doc.GetAllocator();

    detail::transform_camera_to_schema(doc, alloc);

    ASSERT_TRUE(doc.HasMember("extrinsics"));
    auto& ext = doc["extrinsics"];
    ASSERT_TRUE(ext.HasMember("translation"));
    EXPECT_DOUBLE_EQ(ext["translation"][0].GetDouble(), 1.0);
    EXPECT_DOUBLE_EQ(ext["translation"][1].GetDouble(), 2.0);
    EXPECT_DOUBLE_EQ(ext["translation"][2].GetDouble(), 3.0);
    ASSERT_TRUE(ext.HasMember("rotation"));
    ASSERT_TRUE(ext.HasMember("scale"));
}

TEST(TransformCameraTest, AlreadyNestedExtrinsicsUnchanged) {
    const char* json = R"({
        "uid": "cam1", "name": "cam1",
        "extrinsics": {
            "translation": [1.0, 2.0, 3.0],
            "rotation": [10.0, 20.0, 30.0],
            "scale": [1.0, 1.0, 1.0]
        }
    })";
    rapidjson::Document doc;
    doc.Parse(json);
    auto& alloc = doc.GetAllocator();

    detail::transform_camera_to_schema(doc, alloc);

    // extrinsics should be unchanged
    EXPECT_DOUBLE_EQ(doc["extrinsics"]["translation"][0].GetDouble(), 1.0);
}

TEST(TransformCameraTest, DistortionMovedInsideIntrinsics) {
    const char* json = R"({
        "uid": "cam1", "name": "cam1",
        "distortion": {"k1": 0.1, "k2": 0.2, "p1": 0.01, "p2": 0.02},
        "translation": [1.0, 2.0, 3.0],
        "rotation": [10.0, 20.0, 30.0],
        "scale": [1.0, 1.0, 1.0]
    })";
    rapidjson::Document doc;
    doc.Parse(json);
    auto& alloc = doc.GetAllocator();

    detail::transform_camera_to_schema(doc, alloc);

    ASSERT_TRUE(doc.HasMember("intrinsics"));
    ASSERT_TRUE(doc["intrinsics"].HasMember("distortion"));
    EXPECT_DOUBLE_EQ(doc["intrinsics"]["distortion"]["k1"].GetDouble(), 0.1);
}

TEST(TransformCameraTest, DistortionMergesIntoExistingIntrinsics) {
    const char* json = R"({
        "uid": "cam1", "name": "cam1",
        "intrinsics": {"fx": 500.0},
        "distortion": {"k1": 0.1, "k2": 0.2, "p1": 0.01, "p2": 0.02},
        "translation": [1.0, 2.0, 3.0],
        "rotation": [10.0, 20.0, 30.0],
        "scale": [1.0, 1.0, 1.0]
    })";
    rapidjson::Document doc;
    doc.Parse(json);
    auto& alloc = doc.GetAllocator();

    detail::transform_camera_to_schema(doc, alloc);

    ASSERT_TRUE(doc["intrinsics"].HasMember("distortion"));
    EXPECT_DOUBLE_EQ(doc["intrinsics"]["distortion"]["k1"].GetDouble(), 0.1);
    // Original fx should still be there
    EXPECT_DOUBLE_EQ(doc["intrinsics"]["fx"].GetDouble(), 500.0);
}

TEST(TransformCameraTest, DistortionAlreadyInsideIntrinsicsUnchanged) {
    const char* json = R"({
        "uid": "cam1", "name": "cam1",
        "intrinsics": {"distortion": {"k1": 0.5}},
        "distortion": {"k1": 0.9},
        "translation": [1.0, 2.0, 3.0],
        "rotation": [10.0, 20.0, 30.0],
        "scale": [1.0, 1.0, 1.0]
    })";
    rapidjson::Document doc;
    doc.Parse(json);
    auto& alloc = doc.GetAllocator();

    detail::transform_camera_to_schema(doc, alloc);

    // Should keep the existing intrinsics.distortion (not overwrite)
    EXPECT_DOUBLE_EQ(doc["intrinsics"]["distortion"]["k1"].GetDouble(), 0.5);
}

// ---------------------------------------------------------------------------
// detail::transform_api_scenes tests
// ---------------------------------------------------------------------------

TEST(TransformApiScenesTest, TransformsArrayOfScenes) {
    const char* json = R"([{
        "uid": "scene1", "name": "Scene 1",
        "cameras": [{
            "uid": "cam1", "name": "cam1",
            "translation": [1.0, 2.0, 3.0],
            "rotation": [10.0, 20.0, 30.0],
            "scale": [1.0, 1.0, 1.0]
        }]
    }])";
    rapidjson::Document doc;
    doc.Parse(json);

    detail::transform_api_scenes(doc);

    ASSERT_TRUE(doc[0]["cameras"][0].HasMember("extrinsics"));
    EXPECT_DOUBLE_EQ(doc[0]["cameras"][0]["extrinsics"]["translation"][0].GetDouble(), 1.0);
}

TEST(TransformApiScenesTest, NonArrayInputIsNoOp) {
    rapidjson::Document doc;
    doc.SetObject();
    detail::transform_api_scenes(doc);
    EXPECT_TRUE(doc.IsObject());
}

TEST(TransformApiScenesTest, SceneWithNoCamerasIsSkipped) {
    const char* json = R"([{"uid": "scene1", "name": "Scene 1"}])";
    rapidjson::Document doc;
    doc.Parse(json);

    detail::transform_api_scenes(doc);
    // No crash, no cameras added
    EXPECT_FALSE(doc[0].HasMember("cameras"));
}

// ---------------------------------------------------------------------------
// detail::validate_scenes tests
// ---------------------------------------------------------------------------

class ValidateScenesTest : public ::testing::Test {
protected:
    void SetUp() override { Logger::init("warn"); }
    void TearDown() override { Logger::shutdown(); }

    std::filesystem::path schema_path_ =
        std::filesystem::path(TRACKER_SCHEMA_DIR) / "scene.schema.json";
};

TEST_F(ValidateScenesTest, ValidScenePasses) {
    const char* json = R"([{
        "uid": "3bc091c7-e449-46a0-9540-29c499bca18c",
        "name": "Retail",
        "cameras": [{
            "uid": "camera1", "name": "camera1",
            "intrinsics": {
                "fx": 571.26, "fy": 571.26, "cx": 320.0, "cy": 240.0,
                "distortion": {"k1": 0.0, "k2": 0.0, "p1": 0.0, "p2": 0.0}
            },
            "extrinsics": {
                "translation": [2.665, 1.008, 2.604],
                "rotation": [-137.859, -19.441, -15.385],
                "scale": [1.0, 1.0, 1.0]
            }
        }]
    }])";
    rapidjson::Document doc;
    doc.Parse(json);

    auto result = detail::validate_scenes(doc, schema_path_);
    EXPECT_EQ(result.GetArray().Size(), 1);
}

TEST_F(ValidateScenesTest, InvalidSceneSkipped) {
    // Missing required "uid" field — scene should be skipped, not throw
    const char* json = R"([{"name": "Bad Scene", "cameras": []}])";
    rapidjson::Document doc;
    doc.Parse(json);

    auto result = detail::validate_scenes(doc, schema_path_);
    EXPECT_EQ(result.GetArray().Size(), 0);
}

TEST_F(ValidateScenesTest, MixOfValidAndInvalidScenes) {
    // First scene is invalid (missing uid), second is valid
    const char* json = R"([
        {"name": "Bad Scene"},
        {
            "uid": "valid-uid",
            "name": "Good Scene",
            "cameras": [{
                "uid": "cam1", "name": "cam1",
                "intrinsics": {
                    "fx": 571.26, "fy": 571.26, "cx": 320.0, "cy": 240.0,
                    "distortion": {"k1": 0.0, "k2": 0.0, "p1": 0.0, "p2": 0.0}
                },
                "extrinsics": {
                    "translation": [2.665, 1.008, 2.604],
                    "rotation": [-137.859, -19.441, -15.385],
                    "scale": [1.0, 1.0, 1.0]
                }
            }]
        }
    ])";
    rapidjson::Document doc;
    doc.Parse(json);

    auto result = detail::validate_scenes(doc, schema_path_);
    EXPECT_EQ(result.GetArray().Size(), 1);
    EXPECT_STREQ(result[0]["name"].GetString(), "Good Scene");
}

TEST_F(ValidateScenesTest, EmptyArrayReturnsEmpty) {
    rapidjson::Document doc;
    doc.SetArray();

    auto result = detail::validate_scenes(doc, schema_path_);
    EXPECT_EQ(result.GetArray().Size(), 0);
}

TEST_F(ValidateScenesTest, CameraLessSceneRequiresValidChildLinks) {
    const char* json = R"([
        {"uid": "no-cameras", "name": "A", "cameras": []},
        {"uid": "empty-children", "name": "B", "cameras": [], "children": []},
        {"uid": "bad-link", "name": "C", "cameras": [], "children": [{"retrack": true}]},
        {"uid": "bad-transform", "name": "D", "cameras": [],
         "children": [{"uid": "x", "transform": {"translation": [1, 2]}}]},
        {"uid": "parent", "name": "E", "cameras": [],
         "children": [{"uid": "child", "retrack": false,
                       "transform": {"translation": [1, 2, 3]}}]}
    ])";
    rapidjson::Document doc;
    doc.Parse(json);

    auto result = detail::validate_scenes(doc, schema_path_);

    ASSERT_EQ(result.GetArray().Size(), 1);
    EXPECT_STREQ(result[0]["uid"].GetString(), "parent");
}

TEST(SceneParserChildrenTest, MissingTransformMembersDefaultToIdentity) {
    rapidjson::Document doc;
    doc.Parse(R"({"uid": "p", "name": "P", "cameras": [],
                  "children": [{"uid": "c", "transform": {"translation": [1, 2, 3]}}]})");

    const auto scene = detail::parse_scene(doc);

    ASSERT_EQ(scene.children.size(), 1u);
    EXPECT_TRUE(scene.children[0].retrack);
    EXPECT_DOUBLE_EQ(scene.children[0].transform.translation[2], 3.0);
    EXPECT_DOUBLE_EQ(scene.children[0].transform.scale[0], 1.0);
    EXPECT_DOUBLE_EQ(scene.children[0].transform.rotation[0], 0.0);
}

TEST(ValidateScenesTest_NoFixture, MissingSchemaFileThrows) {
    rapidjson::Document doc;
    doc.SetArray();
    EXPECT_THROW(detail::validate_scenes(doc, "/nonexistent/schema.json"), std::runtime_error);
}

TEST(ValidateScenesTest_NoFixture, MalformedSchemaFileThrows) {
    TempFile bad_schema("this is not valid json {{{");
    rapidjson::Document doc;
    doc.SetArray();
    EXPECT_THROW(detail::validate_scenes(doc, bad_schema.path()), std::runtime_error);
}

// ---------------------------------------------------------------------------
// detail::read_file_trimmed tests
// ---------------------------------------------------------------------------

TEST(ReadFileTrimmedTest, ReadsAndTrimsTrailingWhitespace) {
    TempFile f("hello world  \n\n");
    EXPECT_EQ(detail::read_file_trimmed(f.path()), "hello world");
}

TEST(ReadFileTrimmedTest, MissingFileThrows) {
    EXPECT_THROW(detail::read_file_trimmed("/nonexistent/file.txt"), std::runtime_error);
}

// ---------------------------------------------------------------------------
// Full ApiSceneLoader pipeline via mock
// ---------------------------------------------------------------------------

class ApiSceneLoaderPipelineTest : public ::testing::Test {
protected:
    void SetUp() override { Logger::init("warn"); }
    void TearDown() override { Logger::shutdown(); }

    std::filesystem::path schema_dir_ = std::filesystem::path(TRACKER_SCHEMA_DIR);

    // Minimal valid Manager API response with one scene and one camera
    std::string make_api_response() {
        return R"({
            "results": [{
                "uid": "scene-001",
                "name": "TestScene",
                "cameras": [{
                    "uid": "cam1",
                    "name": "Camera 1",
                    "translation": [1.0, 2.0, 3.0],
                    "rotation": [-90.0, 0.0, 0.0],
                    "scale": [1.0, 1.0, 1.0],
                    "distortion": {"k1": 0.1, "k2": 0.0, "p1": 0.0, "p2": 0.0},
                    "intrinsics": {
                        "fx": 500.0, "fy": 500.0,
                        "cx": 320.0, "cy": 240.0
                    }
                }]
            }]
        })";
    }
};

TEST_F(ApiSceneLoaderPipelineTest, FullPipelineReturnsScenes) {
    TempFile auth_file(R"({"user": "admin", "password": "pass123"})");

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = auth_file.path().string();

    auto factory = make_mock_factory(make_api_response());
    auto loader = create_api_scene_loader(mgr, schema_dir_, factory);

    auto scenes = loader->load();
    ASSERT_EQ(scenes.size(), 1);
    EXPECT_EQ(scenes[0].uid, "scene-001");
    EXPECT_EQ(scenes[0].name, "TestScene");
    ASSERT_EQ(scenes[0].cameras.size(), 1);
    EXPECT_EQ(scenes[0].cameras[0].uid, "cam1");
    EXPECT_DOUBLE_EQ(scenes[0].cameras[0].extrinsics.translation[0], 1.0);
    EXPECT_DOUBLE_EQ(scenes[0].cameras[0].extrinsics.translation[1], 2.0);
    EXPECT_DOUBLE_EQ(scenes[0].cameras[0].extrinsics.translation[2], 3.0);
    EXPECT_DOUBLE_EQ(scenes[0].cameras[0].intrinsics.fx, 500.0);
    EXPECT_DOUBLE_EQ(scenes[0].cameras[0].intrinsics.distortion.k1, 0.1);
    EXPECT_TRUE(loader->objectClasses().empty());
}

TEST_F(ApiSceneLoaderPipelineTest, CameraLessParentLoadsLinkedChildren) {
    TempFile auth_file(R"({"user": "admin", "password": "pass123"})");
    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = auth_file.path().string();

    // The Manager's own `children` (nested scene dumps) must be replaced by the link rows.
    const std::string scenes = R"({"results": [
        {"uid": "parent", "name": "Parent", "cameras": [],
         "children": [{"name": "remote-one", "uid": "ignored"}]},
        {"uid": "other", "name": "Other", "cameras": []}]})";
    const std::string rows = R"({"results": [
        {"child": "local-child", "parent": "parent", "retrack": false,
         "transform": {"translation": [1, 2, 3], "rotation": [0, 0, 90], "scale": [2, 2, 2]}},
        {"remote_child_id": "remote-child", "parent": "parent",
         "mqtt_username": "u", "mqtt_password": "secret"},
        {"child": "orphan", "parent": "unknown-parent"}]})";

    auto loader = create_api_scene_loader(mgr, schema_dir_,
                                          make_mock_factory(scenes, R"({"results":[]})", rows));

    auto loaded = loader->load();

    ASSERT_EQ(loaded.size(), 1u) << "scene without cameras and children is invalid";
    ASSERT_EQ(loaded[0].uid, "parent");
    ASSERT_EQ(loaded[0].children.size(), 2u);
    EXPECT_EQ(loaded[0].children[0].uid, "local-child");
    EXPECT_FALSE(loaded[0].children[0].retrack);
    EXPECT_DOUBLE_EQ(loaded[0].children[0].transform.translation[2], 3.0);
    EXPECT_DOUBLE_EQ(loaded[0].children[0].transform.rotation[2], 90.0);
    EXPECT_DOUBLE_EQ(loaded[0].children[0].transform.scale[0], 2.0);
    EXPECT_EQ(loaded[0].children[1].uid, "remote-child");
    EXPECT_TRUE(loaded[0].children[1].retrack);
    EXPECT_DOUBLE_EQ(loaded[0].children[1].transform.scale[1], 1.0);
}

TEST_F(ApiSceneLoaderPipelineTest, ChildLinkFetchFailureKeepsScenes) {
    TempFile auth_file(R"({"user": "admin", "password": "pass123"})");
    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = auth_file.path().string();
    const auto response = make_api_response();

    auto loader = create_api_scene_loader(
        mgr, schema_dir_, [response](const ManagerConfig&) -> std::unique_ptr<IManagerRestClient> {
            auto mock = std::make_unique<test::MockManagerRestClient>();
            EXPECT_CALL(*mock, authenticate(_, _));
            EXPECT_CALL(*mock, fetchScenes()).WillOnce(Return(response));
            EXPECT_CALL(*mock, fetchAssets()).WillOnce(Return(R"({"results":[]})"));
            EXPECT_CALL(*mock, fetchChildScenes())
                .WillOnce(Throw(std::runtime_error("child endpoint failed")));
            return mock;
        });

    auto loaded = loader->load();

    ASSERT_EQ(loaded.size(), 1u);
    EXPECT_TRUE(loaded[0].children.empty());
}

TEST(AttachChildLinksTest, CopiesOnlyLinkFields) {
    rapidjson::Document scenes;
    scenes.Parse(R"([{"uid": "p", "name": "P", "cameras": []}])");
    detail::attach_child_links(
        scenes, R"({"results": [{"child": "c", "parent": "p", "mqtt_password": "secret"}]})");

    ASSERT_TRUE(scenes[0].HasMember("children"));
    ASSERT_EQ(scenes[0]["children"].Size(), 1u);
    const auto& link = scenes[0]["children"][0];
    EXPECT_STREQ(link["uid"].GetString(), "c");
    EXPECT_FALSE(link.HasMember("mqtt_password"));
}

TEST(AttachChildLinksTest, MalformedResponseLeavesNoChildren) {
    Logger::init("warn");
    rapidjson::Document scenes;
    scenes.Parse(R"([{"uid": "p", "name": "P", "cameras": [], "children": [{"name": "x"}]}])");

    detail::attach_child_links(scenes, "not json");

    EXPECT_FALSE(scenes[0].HasMember("children"));
    Logger::shutdown();
}

TEST_F(ApiSceneLoaderPipelineTest, LoadsObjectClassesFromAssets) {
    TempFile auth_file(R"({"user": "admin", "password": "pass123"})");

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = auth_file.path().string();

    const std::string assets = R"({
        "results": [
            {"name": "person", "shift_type": 1, "x_size": 0.5, "y_size": 0.5,
             "rotation_from_velocity": false},
            {"name": "FW190D", "shift_type": 2, "x_size": 1.0, "y_size": 1.0,
             "rotation_from_velocity": true}
        ]
    })";
    auto factory = make_mock_factory(make_api_response(), assets);
    auto loader = create_api_scene_loader(mgr, schema_dir_, factory);

    auto scenes = loader->load();
    ASSERT_EQ(scenes.size(), 1u);
    EXPECT_EQ(loader->objectClasses().size(), 2u);
    const auto plane = lookupObjectClass(loader->objectClasses(), "FW190D");
    EXPECT_EQ(plane.shift_type, ObjectClassConfig::kShiftType2);
    EXPECT_TRUE(plane.rotation_from_velocity);
    EXPECT_FALSE(lookupObjectClass(loader->objectClasses(), "person").rotation_from_velocity);
}

TEST_F(ApiSceneLoaderPipelineTest, AssetsFailureKeepsScenesAndEmptiesObjectClasses) {
    TempFile auth_file(R"({"user": "admin", "password": "pass123"})");

    ManagerConfig mgr;
    mgr.url = "https://localhost:443";
    mgr.auth_path = auth_file.path().string();

    const std::string scenes_response = make_api_response();
    const ManagerClientFactory fetch_throws =
        [scenes_response](const ManagerConfig&) -> std::unique_ptr<IManagerRestClient> {
        auto mock = std::make_unique<test::MockManagerRestClient>();
        EXPECT_CALL(*mock, authenticate(_, _)).Times(1);
        EXPECT_CALL(*mock, fetchScenes()).WillOnce(Return(scenes_response));
        EXPECT_CALL(*mock, fetchAssets())
            .WillOnce(Throw(std::runtime_error("Manager API assets request failed (HTTP 500)")));
        return mock;
    };

    for (const auto& factory : {fetch_throws, make_mock_factory(scenes_response, "not json")}) {
        auto loader = create_api_scene_loader(mgr, schema_dir_, factory);
        EXPECT_EQ(loader->load().size(), 1u);
        EXPECT_TRUE(loader->objectClasses().empty());
    }
}

TEST_F(ApiSceneLoaderPipelineTest, MultipleScenesAndCameras) {
    TempFile auth_file(R"({"user": "admin", "password": "pass"})");
    std::string response = R"({
        "results": [
            {
                "uid": "scene-1", "name": "Scene One",
                "cameras": [
                    {
                        "uid": "cam1", "name": "Cam 1",
                        "translation": [1.0, 0.0, 0.0],
                        "rotation": [0.0, 0.0, 0.0],
                        "scale": [1.0, 1.0, 1.0]
                    },
                    {
                        "uid": "cam2", "name": "Cam 2",
                        "translation": [2.0, 0.0, 0.0],
                        "rotation": [0.0, 0.0, 0.0],
                        "scale": [1.0, 1.0, 1.0]
                    }
                ]
            },
            {
                "uid": "scene-2", "name": "Scene Two",
                "cameras": [{
                    "uid": "cam3", "name": "Cam 3",
                    "translation": [3.0, 0.0, 0.0],
                    "rotation": [0.0, 0.0, 0.0],
                    "scale": [1.0, 1.0, 1.0]
                }]
            }
        ]
    })";

    ManagerConfig mgr;
    mgr.url = "https://localhost";
    mgr.auth_path = auth_file.path().string();

    auto factory = make_mock_factory(response);
    auto loader = create_api_scene_loader(mgr, schema_dir_, factory);

    auto scenes = loader->load();
    ASSERT_EQ(scenes.size(), 2);
    EXPECT_EQ(scenes[0].cameras.size(), 2);
    EXPECT_EQ(scenes[1].cameras.size(), 1);
    EXPECT_EQ(scenes[1].cameras[0].uid, "cam3");
}

TEST_F(ApiSceneLoaderPipelineTest, InvalidJsonResponseThrows) {
    TempFile auth_file(R"({"user": "admin", "password": "pass"})");

    ManagerConfig mgr;
    mgr.url = "https://localhost";
    mgr.auth_path = auth_file.path().string();

    auto factory = make_mock_factory("not json at all");
    auto loader = create_api_scene_loader(mgr, schema_dir_, factory);

    EXPECT_THROW(loader->load(), std::runtime_error);
}

TEST_F(ApiSceneLoaderPipelineTest, MissingResultsArrayThrows) {
    TempFile auth_file(R"({"user": "admin", "password": "pass"})");

    ManagerConfig mgr;
    mgr.url = "https://localhost";
    mgr.auth_path = auth_file.path().string();

    auto factory = make_mock_factory(R"({"data": []})");
    auto loader = create_api_scene_loader(mgr, schema_dir_, factory);

    EXPECT_THROW(loader->load(), std::runtime_error);
}

TEST_F(ApiSceneLoaderPipelineTest, ResultsNotArrayThrows) {
    TempFile auth_file(R"({"user": "admin", "password": "pass"})");

    ManagerConfig mgr;
    mgr.url = "https://localhost";
    mgr.auth_path = auth_file.path().string();

    auto factory = make_mock_factory(R"({"results": "not an array"})");
    auto loader = create_api_scene_loader(mgr, schema_dir_, factory);

    EXPECT_THROW(loader->load(), std::runtime_error);
}

TEST_F(ApiSceneLoaderPipelineTest, EmptyResultsReturnsNoScenes) {
    TempFile auth_file(R"({"user": "admin", "password": "pass"})");

    ManagerConfig mgr;
    mgr.url = "https://localhost";
    mgr.auth_path = auth_file.path().string();

    auto factory = make_mock_factory(R"({"results": []})");
    auto loader = create_api_scene_loader(mgr, schema_dir_, factory);

    auto scenes = loader->load();
    EXPECT_TRUE(scenes.empty());
}

TEST_F(ApiSceneLoaderPipelineTest, SchemaValidationFailureSkipsInvalidScenes) {
    TempFile auth_file(R"({"user": "admin", "password": "pass"})");
    // Scene missing required "uid" field — should be skipped, not throw
    std::string response = R"({"results": [{"name": "Bad", "cameras": []}]})";

    ManagerConfig mgr;
    mgr.url = "https://localhost";
    mgr.auth_path = auth_file.path().string();

    auto factory = make_mock_factory(response);
    auto loader = create_api_scene_loader(mgr, schema_dir_, factory);

    auto scenes = loader->load();
    EXPECT_TRUE(scenes.empty());
}

// ---------------------------------------------------------------------------
// scene_parser.hpp coverage: require_array3 non-number element (lines 45-46)
// ---------------------------------------------------------------------------

TEST(SceneParserTest, RequireArray3NonNumberElementThrows) {
    // Translation array with string instead of number
    const char* json = R"({
        "uid": "scene1", "name": "Scene",
        "cameras": [{
            "uid": "cam1", "name": "cam1",
            "extrinsics": {
                "translation": [1.0, "not-a-number", 3.0],
                "rotation": [0.0, 0.0, 0.0],
                "scale": [1.0, 1.0, 1.0]
            }
        }]
    })";
    rapidjson::Document doc;
    doc.Parse(json);

    EXPECT_THROW(detail::parse_scene(doc), std::runtime_error);
}

} // namespace
} // namespace tracker
