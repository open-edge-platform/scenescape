# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#
# Fails when the shared library exports Embree symbols (design §5.7: static, hidden, excluded).
execute_process(COMMAND ${NM} -D --defined-only ${LIBRARY} OUTPUT_VARIABLE symbols RESULT_VARIABLE result)
if(NOT result EQUAL 0)
  message(FATAL_ERROR "nm failed on ${LIBRARY}")
endif()
if(symbols MATCHES " rtc[A-Z]|embree")
  message(FATAL_ERROR "${LIBRARY} exports Embree symbols")
endif()
if(NOT symbols MATCHES "AmodalReasoner")
  message(FATAL_ERROR "${LIBRARY} does not export the oc:: API")
endif()
