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

"""Single Flexiv connected through the existing data collector."""

from robots.flexiv.robot_spec import get_robot_spec, get_toolkit


def native_catalog(*, control_mode: str = "native") -> list[dict]:
    from robots.flexiv.catalog import catalog

    return catalog(control_mode=control_mode)


def generated_availability(item: dict) -> tuple[bool, str | None]:
    from robots.flexiv.catalog import generated_availability as check

    return check(item)


def filter_task_tools(
    selected: list[dict], *, config: dict, request: dict
) -> list[dict]:
    if config.get("control_mode") == "eef_absolute":
        from robots.flexiv.prompt_bundle import inspection_task

        if inspection_task(
            request.get("task_key", "default"), request.get("instruction", "")
        ):
            return [tool for tool in selected if tool["category"] != "control"]
    return selected


__all__ = [
    "filter_task_tools",
    "generated_availability",
    "get_robot_spec",
    "get_toolkit",
    "native_catalog",
]
