# Copyright 2026 The RPent Authors.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""LIBERO robot extension."""

from robots.libero.robot_spec import get_robot_spec, get_toolkit


def native_catalog() -> list[dict]:
    from robots.libero.catalog import native_catalog as catalog

    return catalog()


def default_tool_selected(tool: dict) -> bool:
    from robots.libero.catalog import default_tool_selected as check

    return check(tool)


__all__ = ["default_tool_selected", "get_robot_spec", "get_toolkit", "native_catalog"]
