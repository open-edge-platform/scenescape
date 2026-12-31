// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

#pragma once

// Normal-distribution primitives with SciPy 1.17's exact algorithms (see normal_cdf.cpp).
namespace oc::third_party::xsf {

double erfcx(double x);     ///< exp(x^2) erfc(x), Faddeeva package
double erfc(double x);      ///< Cephes erfc
double ndtr(double x);      ///< standard normal CDF, Cephes
double log_ndtr(double x);  ///< log of the standard normal CDF, xsf

}  // namespace oc::third_party::xsf
