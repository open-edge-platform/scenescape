// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

// The library is built with hidden visibility; OC_API marks the exported public API.
#if defined(__GNUC__) || defined(__clang__)
#define OC_API __attribute__((visibility("default")))
#else
#define OC_API
#endif
