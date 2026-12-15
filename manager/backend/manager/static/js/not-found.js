// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

/**
 * Not Found page: show "Go back" only when there is history to return to.
 * External file so CSP script-src 'self' allows it.
 */
(function () {
  var back = document.getElementById("ss-404-back");
  if (!back || window.history.length <= 1) {
    return;
  }
  back.hidden = false;
  back.addEventListener("click", function () {
    window.history.back();
  });
})();
