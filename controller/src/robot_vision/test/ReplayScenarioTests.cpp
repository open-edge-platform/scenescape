// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// Replays canonical observation data (tracker/schema/observation-data.schema.json), e.g. a dataset processed by the
// observation processor service with tools/tracker/evaluation/replay, through MultipleObjectTracker with the Tracker
// Service's filter, association and track lifecycle settings, and records every variant with ScenarioRecorder.
//
// Runs only with RV_REPLAY_DIR set, a directory with
//   replay_config.json      {"category", "footprint_z", "split_timestamps", "camera_order",
//                            "variants": [{"name", "measurement_noise_scale", "tracking"}]};
//                           "tracking" holds the tracking block of the Tracker Service config (tracker/schema/
//                           config.schema.json): time_chunking_rate_fps, the lifecycle times, association and filter
//   observation-data.jsonl  one line per camera frame
//   groundtruth.jsonl       optional canonical ground truth, copied into the recording
// and RV_SCENARIO_DIR, where each variant is written to $RV_SCENARIO_DIR/<Suite>.<Test>/<variant>/.
//
// Frames: one track() per distinct timestamp with the measurements of all cameras at it, also when there are none,
// unlike the Tracker Service's arrival-time chunks. At a timestamp in split_timestamps each camera with measurements
// gets its own track() instead, in camera_order and then in file order, as when the live scheduler split the cameras
// of a timestamp into consecutive chunks (temporary, see .github/plans/plan-observation-replay.md). Measurements of the
// configured category with status ok become detections as the Tracker Service applies them
// (remote_observation_processor.cpp): the mean, R symmetrized and scaled by measurement_noise_scale, z measured, no
// orientation; any other measurement is dropped and counted.

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <map>
#include <optional>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include <gtest/gtest.h>
#include <rapidjson/document.h>

#include "support/ScenarioRecorder.hpp"
#include "support/TrackerRun.hpp"

namespace {

using namespace rv::tracking::test;
using rv::tracking::MeasurementIndex;
using rv::tracking::TrackedObject;
using rv::tracking::TrackManagerConfig;

constexpr const char *kReplayDirectoryVariable = "RV_REPLAY_DIR";
constexpr int kReplayObjectId = 1; // replayed detections carry no ground-truth object id

struct ReplayVariant
{
  std::string name;
  Association association;
  TrackManagerConfig config;
  int fps = 15;
  double measurementNoiseScale = 1.0;
};

struct ReplayConfig
{
  std::string category;
  bool footprintZ = true;
  std::set<std::int64_t> splitTimes; // [µs since the epoch]
  std::vector<std::string> cameraOrder;
  std::vector<ReplayVariant> variants;
};

struct ReplayObservations
{
  std::vector<double> times; // distinct frame times [s since the epoch]
  std::vector<Observation> observations;
  std::vector<std::string> cameras; // in order of their first frame
  int dropped = 0;                  // measurements of the category without a usable mean or R, or not ok
};

std::string readFile(const std::filesystem::path &path)
{
  std::ifstream file(path);
  if (!file)
  {
    throw std::runtime_error("cannot read " + path.string());
  }
  std::stringstream text;
  text << file.rdbuf();
  return text.str();
}

rapidjson::Document parseJson(std::string_view text, const std::string &where)
{
  rapidjson::Document document;
  document.Parse<rapidjson::kParseFullPrecisionFlag>(text.data(), text.size());
  if (document.HasParseError())
  {
    throw std::runtime_error(where + ": invalid JSON at offset " + std::to_string(document.GetErrorOffset()));
  }
  return document;
}

const rapidjson::Value *member(const rapidjson::Value &object, const char *name)
{
  if (!object.IsObject())
  {
    return nullptr;
  }
  const auto found = object.FindMember(name);
  return found != object.MemberEnd() && !found->value.IsNull() ? &found->value : nullptr;
}

double number(const rapidjson::Value &object, const char *name, double fallback)
{
  const auto *value = member(object, name);
  if (value == nullptr)
  {
    return fallback;
  }
  if (!value->IsNumber())
  {
    throw std::runtime_error(std::string("replay_config.json: ") + name + " must be a number");
  }
  return value->GetDouble();
}

std::string text(const rapidjson::Value &object, const char *name, std::string fallback)
{
  const auto *value = member(object, name);
  return value != nullptr && value->IsString() ? std::string(value->GetString(), value->GetStringLength()) : fallback;
}

// ISO 8601 UTC ("2026-11-17T15:21:09.242Z" or "...+00:00") -> seconds since the epoch, to the microsecond.
double parseTimestamp(std::string_view timestamp)
{
  int year = 0;
  unsigned month = 0;
  unsigned day = 0;
  int hour = 0;
  int minute = 0;
  int second = 0;
  int consumed = 0;
  const std::string value(timestamp);
  if (std::sscanf(value.c_str(), "%4d-%2u-%2uT%2d:%2d:%2d%n", &year, &month, &day, &hour, &minute, &second, &consumed)
      != 6)
  {
    throw std::runtime_error("invalid timestamp " + value);
  }
  std::int64_t microseconds = 0;
  std::size_t position = static_cast<std::size_t>(consumed);
  if (position < value.size() && value[position] == '.')
  {
    std::int64_t scale = 100000;
    for (++position; position < value.size() && value[position] >= '0' && value[position] <= '9'; ++position)
    {
      microseconds += (value[position] - '0') * scale;
      scale /= 10;
    }
  }
  const std::string_view zone = std::string_view(value).substr(position);
  if (zone != "Z" && zone != "+00:00")
  {
    throw std::runtime_error("timestamp must be UTC: " + value);
  }
  using namespace std::chrono;
  const year_month_day date{std::chrono::year{year} / std::chrono::month{month} / std::chrono::day{day}};
  if (!date.ok() || hour > 23 || minute > 59 || second > 60)
  {
    throw std::runtime_error("invalid date or time in timestamp " + value);
  }
  const auto time = sys_days{date} + hours{hour} + minutes{minute} + seconds{second};
  const auto total = duration_cast<std::chrono::microseconds>(time.time_since_epoch()).count() + microseconds;
  return static_cast<double>(total) * 1e-6;
}

// The association the Tracker Service builds from config.association (association_config.hpp).
Association associationFrom(const rapidjson::Value &tracking)
{
  static const rapidjson::Value kEmpty(rapidjson::kObjectType);
  const auto *found = member(tracking, "association");
  const auto &association = found != nullptr ? *found : kEmpty;
  const auto method = text(association, "method", "position_mahalanobis");
  Association result;
  if (method == "position_mahalanobis")
  {
    result = positionMahalanobisAssociation(number(association, "gate_probability", 0.99),
                                            number(association, "max_radius_m", 10.0));
  }
  else if (method == "euclidean")
  {
    result = euclideanAssociation(number(association, "max_radius_m", 2.0));
  }
  else
  {
    throw std::runtime_error("replay_config.json: unknown association method " + method);
  }
  result.birthClusterRadiusM = number(association, "birth_cluster_radius_m", rv::tracking::kDefaultBirthClusterRadiusM);
  return result;
}

// The robot_vision configuration the Tracker Service builds from its tracking config (build_tracker_config()).
TrackManagerConfig trackManagerConfigFrom(const rapidjson::Value &tracking)
{
  auto config = productionTrackerConfig();
  config.mMaxUnreliableTime = number(tracking, "max_unreliable_time_s", config.mMaxUnreliableTime);
  config.mNonMeasurementTimeDynamic
    = number(tracking, "non_measurement_time_dynamic_s", config.mNonMeasurementTimeDynamic);
  config.mNonMeasurementTimeStatic
    = number(tracking, "non_measurement_time_static_s", config.mNonMeasurementTimeStatic);
  if (const auto *filter = member(tracking, "filter"))
  {
    config.mDefaultProcessNoise = number(*filter, "process_noise", config.mDefaultProcessNoise);
    config.mDefaultMeasurementNoise = number(*filter, "base_measurement_noise", config.mDefaultMeasurementNoise);
    config.mInitStateCovariance = number(*filter, "init_state_covariance", config.mInitStateCovariance);
  }
  return config;
}

ReplayConfig loadConfig(const std::filesystem::path &file)
{
  const auto document = parseJson(readFile(file), file.string());
  ReplayConfig config;
  config.category = text(document, "category", "person");
  if (const auto *footprint = member(document, "footprint_z"); footprint != nullptr && footprint->IsBool())
  {
    config.footprintZ = footprint->GetBool();
  }
  if (const auto *split = member(document, "split_timestamps"))
  {
    if (!split->IsArray())
    {
      throw std::runtime_error("replay_config.json: split_timestamps must be an array");
    }
    for (const auto &timestamp : split->GetArray())
    {
      if (!timestamp.IsString())
      {
        throw std::runtime_error("replay_config.json: split_timestamps must hold ISO 8601 strings");
      }
      config.splitTimes.insert(toMicroseconds(parseTimestamp(timestamp.GetString())));
    }
  }
  if (const auto *order = member(document, "camera_order"); order != nullptr && order->IsArray())
  {
    for (const auto &camera : order->GetArray())
    {
      if (camera.IsString())
      {
        config.cameraOrder.emplace_back(camera.GetString(), camera.GetStringLength());
      }
    }
  }
  const auto *variants = member(document, "variants");
  if (variants == nullptr || !variants->IsArray() || variants->Empty())
  {
    throw std::runtime_error("replay_config.json: variants must be a non-empty array");
  }
  static const rapidjson::Value kEmpty(rapidjson::kObjectType);
  std::set<std::string> names;
  for (const auto &entry : variants->GetArray())
  {
    const auto *tracking = member(entry, "tracking");
    const auto &trackingConfig = tracking != nullptr ? *tracking : kEmpty;
    ReplayVariant variant;
    variant.name = text(entry, "name", "variant" + std::to_string(config.variants.size()));
    variant.association = associationFrom(trackingConfig);
    variant.config = trackManagerConfigFrom(trackingConfig);
    variant.fps = static_cast<int>(std::lround(number(trackingConfig, "time_chunking_rate_fps", 15.0)));
    variant.measurementNoiseScale = number(entry, "measurement_noise_scale", 1.0);
    if (!(variant.measurementNoiseScale > 0.0) || variant.fps <= 0 || !names.insert(variant.name).second)
    {
      throw std::runtime_error("replay_config.json: variant " + variant.name
                               + " needs a unique name, measurement_noise_scale > 0 and fps > 0");
    }
    config.variants.push_back(std::move(variant));
  }
  return config;
}

bool readArray(const rapidjson::Value &array, int size, double *out)
{
  if (!array.IsArray() || static_cast<int>(array.Size()) != size)
  {
    return false;
  }
  for (int i = 0; i < size; ++i)
  {
    if (!array[i].IsNumber() || !std::isfinite(array[i].GetDouble()))
    {
      return false;
    }
    out[i] = array[i].GetDouble();
  }
  return true;
}

// A Tracker Service input from one "ok" measurement, or nothing when its mean or R is unusable (acceptMeasurement()).
std::optional<TrackedObject> detectionFrom(const rapidjson::Value &measurement, double noiseScale)
{
  std::array<double, TrackedObject::MeasurementSize> mean{};
  const auto *meanValue = member(measurement, "mean");
  const auto *noiseValue = member(measurement, "noise_covariance");
  if (meanValue == nullptr || noiseValue == nullptr
      || !readArray(*meanValue, TrackedObject::MeasurementSize, mean.data()) || !noiseValue->IsArray()
      || static_cast<int>(noiseValue->Size()) != TrackedObject::MeasurementSize)
  {
    return std::nullopt;
  }
  if (!(mean[MeasurementIndex::LENGTH] > 0.0 && mean[MeasurementIndex::WIDTH] > 0.0
        && mean[MeasurementIndex::HEIGHT] > 0.0))
  {
    return std::nullopt;
  }
  TrackedObject::MeasurementMatrix noise;
  for (int row = 0; row < TrackedObject::MeasurementSize; ++row)
  {
    if (!readArray(
          (*noiseValue)[row], TrackedObject::MeasurementSize, noise.val + row * TrackedObject::MeasurementSize))
    {
      return std::nullopt;
    }
  }
  TrackedObject detection;
  detection.x = mean[MeasurementIndex::X];
  detection.y = mean[MeasurementIndex::Y];
  detection.z = mean[MeasurementIndex::Z];
  detection.length = mean[MeasurementIndex::LENGTH];
  detection.width = mean[MeasurementIndex::WIDTH];
  detection.height = mean[MeasurementIndex::HEIGHT];
  detection.z_measured = true;
  // track() drops a detection whose R is not positive definite and counts it (getRejectedDetectionCount()).
  detection.measurementNoiseCov = 0.5 * (noise + noise.t()) * noiseScale;
  return detection;
}

ReplayObservations loadObservations(const std::filesystem::path &file, const std::string &category, double noiseScale)
{
  ReplayObservations result;
  std::set<std::int64_t> times;
  std::ifstream stream(file);
  if (!stream)
  {
    throw std::runtime_error("cannot read " + file.string());
  }
  std::string line;
  for (int number = 1; std::getline(stream, line); ++number)
  {
    if (line.find_first_not_of(" \t\r") == std::string::npos)
    {
      continue;
    }
    const auto frame = parseJson(line, file.string() + ":" + std::to_string(number));
    const double t = parseTimestamp(text(frame, "timestamp", ""));
    times.insert(toMicroseconds(t));
    const std::string camera = text(frame, "camera_id", "camera");
    if (std::find(result.cameras.begin(), result.cameras.end(), camera) == result.cameras.end())
    {
      result.cameras.push_back(camera);
    }
    const auto *measurements = member(frame, "measurements");
    if (measurements == nullptr || !measurements->IsArray())
    {
      continue;
    }
    for (const auto &entry : measurements->GetArray())
    {
      if (text(entry, "category", "") != category)
      {
        continue;
      }
      const auto *measurement = member(entry, "measurement");
      const auto detection = text(entry, "status", "") == "ok" && measurement != nullptr
        ? detectionFrom(*measurement, noiseScale)
        : std::nullopt;
      if (!detection)
      {
        ++result.dropped;
        continue;
      }
      result.observations.push_back({.t = t, .detection = *detection, .sensorId = camera, .objectId = kReplayObjectId});
    }
  }
  for (const auto time : times)
  {
    result.times.push_back(static_cast<double>(time) * 1e-6);
  }
  return result;
}

// Observations of one frame per track() call: all cameras at once, or one camera per call at a split timestamp.
std::vector<std::vector<Observation>> chunksOf(const std::vector<Observation> &frame,
                                               bool split,
                                               const std::vector<std::string> &cameraOrder,
                                               const std::vector<std::string> &fileOrder)
{
  if (!split || frame.empty())
  {
    return {frame};
  }
  std::vector<std::string> order = cameraOrder;
  for (const auto &camera : fileOrder)
  {
    if (std::find(order.begin(), order.end(), camera) == order.end())
    {
      order.push_back(camera);
    }
  }
  std::vector<std::vector<Observation>> chunks;
  for (const auto &camera : order)
  {
    std::vector<Observation> chunk;
    std::copy_if(frame.begin(), frame.end(), std::back_inserter(chunk), [&camera](const Observation &observation) {
      return observation.sensorId == camera;
    });
    if (!chunk.empty())
    {
      chunks.push_back(std::move(chunk));
    }
  }
  return chunks;
}

TEST(ReplayScenarioTest, SplitsFramesByCameraOrder)
{
  const auto observation = [](const char *camera) {
    return Observation{.t = 1.0, .detection = {}, .sensorId = camera, .objectId = kReplayObjectId};
  };
  const std::vector<Observation> frame{observation("b"), observation("a"), observation("c"), observation("a")};
  const auto sensors = [](const std::vector<Observation> &chunk) {
    std::vector<std::string> ids;
    for (const auto &item : chunk)
    {
      ids.push_back(item.sensorId);
    }
    return ids;
  };

  EXPECT_EQ(chunksOf(frame, false, {}, {"a", "b", "c"}).size(), 1U);
  const auto chunks = chunksOf(frame, true, {"c"}, {"b", "a", "c", "d"});
  ASSERT_EQ(chunks.size(), 3U);
  EXPECT_EQ(sensors(chunks[0]), std::vector<std::string>({"c"}));
  EXPECT_EQ(sensors(chunks[1]), std::vector<std::string>({"b"}));
  EXPECT_EQ(sensors(chunks[2]), std::vector<std::string>({"a", "a"}));
  EXPECT_EQ(chunksOf({}, true, {}, {"a"}).size(), 1U); // a frame without measurements still advances the tracker
}

TEST(ReplayScenarioTest, ParsesUtcTimestamps)
{
  EXPECT_DOUBLE_EQ(parseTimestamp("1970-01-01T00:00:01Z"), 1.0);
  EXPECT_EQ(toMicroseconds(parseTimestamp("2026-11-17T15:21:09.242Z")), 1794928869242000);
  EXPECT_EQ(toMicroseconds(parseTimestamp("2026-11-17T15:21:09.242000+00:00")), 1794928869242000);
  EXPECT_THROW(parseTimestamp("2026-11-17T15:21:09.242+01:00"), std::runtime_error);
  EXPECT_THROW(parseTimestamp("2026-02-30T00:00:00Z"), std::runtime_error);
  EXPECT_THROW(parseTimestamp("yesterday"), std::runtime_error);
}

TEST(ReplayScenarioTest, ReplaysObservations)
{
  const char *replayDirectory = std::getenv(kReplayDirectoryVariable);
  if (replayDirectory == nullptr || *replayDirectory == '\0')
  {
    GTEST_SKIP() << kReplayDirectoryVariable << " is not set";
  }
  const char *scenarioDirectory = std::getenv(ScenarioRecorder::kEnvironmentVariable);
  ASSERT_TRUE(scenarioDirectory != nullptr && *scenarioDirectory != '\0')
    << ScenarioRecorder::kEnvironmentVariable << " must be set to record the replay";

  const std::filesystem::path directory(replayDirectory);
  const auto config = loadConfig(directory / "replay_config.json");
  const auto groundTruth = directory / "groundtruth.jsonl";
  for (const auto &variant : config.variants)
  {
    const auto input
      = loadObservations(directory / "observation-data.jsonl", config.category, variant.measurementNoiseScale);
    ASSERT_FALSE(input.observations.empty()) << "no " << config.category << " measurements to replay";

    ScenarioRecorder recorder(variant.name);
    recorder.setCategory(kReplayObjectId, config.category);
    recorder.setFootprintZ(config.footprintZ);
    if (std::filesystem::exists(groundTruth))
    {
      recorder.copyFile(groundTruth, "groundtruth.jsonl");
    }
    recorder.copyFile(directory / "observation-data.jsonl", "observation-data.jsonl");
    recorder.copyFile(directory / "replay_config.json", "replay_config.json");

    // TrackerRun::play() frame by frame, to count the detections track() rejects.
    std::map<std::int64_t, std::vector<Observation>> frames;
    for (const auto &observation : input.observations)
    {
      frames[toMicroseconds(observation.t)].push_back(observation);
    }
    TrackerRun run(variant.association, variant.fps, variant.config, &recorder);
    std::size_t rejected = 0;
    std::size_t split = 0;
    for (const double t : input.times)
    {
      const auto key = toMicroseconds(t);
      const bool splitFrame = config.splitTimes.contains(key);
      split += splitFrame ? 1 : 0;
      for (const auto &chunk : chunksOf(frames[key], splitFrame, config.cameraOrder, input.cameras))
      {
        run.step(t, chunk);
        rejected += run.mTracker.getRejectedDetectionCount();
      }
    }
    EXPECT_EQ(split, config.splitTimes.size()) << "split_timestamps without a frame";
    EXPECT_EQ(rejected, 0U) << "track() rejected detections with an invalid R";

    std::cout << "[replay] " << variant.name << ": " << input.times.size() << " frames (" << split << " split), "
              << input.observations.size() << " detections, " << input.dropped << " measurements dropped, " << rejected
              << " rejected by track(), " << run.publishedTracksOf(kReplayObjectId).size() << " published tracks -> "
              << recorder.directory() << std::endl;
  }
}

} // namespace
