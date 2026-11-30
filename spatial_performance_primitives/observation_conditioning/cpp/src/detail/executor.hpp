// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

#include <memory>
#include <utility>

#include <tbb/task_arena.h>

#include "observation_conditioning/types.hpp"

namespace oc::detail {

/// Runs parallel work in the caller's TBB context, or in an own arena when
/// ExecutionOptions::max_threads > 0, so a host process is not oversubscribed (design §5.8).
class Executor {
public:
    explicit Executor(const ExecutionOptions& options) : options_(options) {
        if (options.max_threads > 0) {
            arena_ = std::make_unique<tbb::task_arena>(options.max_threads);
        }
    }

    /// Calls `work()` (which may start TBB algorithms) inside the arena; thread-safe.
    template <class Work>
    void run(Work&& work) const {
        if (arena_) {
            arena_->execute(std::forward<Work>(work));
        } else {
            std::forward<Work>(work)();
        }
    }

    const ExecutionOptions& options() const noexcept { return options_; }

private:
    ExecutionOptions options_;
    std::unique_ptr<tbb::task_arena> arena_;
};

}  // namespace oc::detail
