# Copyright 2026 The RPent Authors.
# Licensed under the Apache License, Version 2.0.
"""Selectable UniVTAC tools with recorded sensor frames and isolated programs."""

import hashlib
import inspect
import json
import threading
import time
import uuid
from functools import partial
from pathlib import Path

import numpy as np

from robots.libero.research.library import Sandbox, digest, validate_tools
from robots.libero.research.native import _OMITTED, _arguments_model
from robots.univtac import (
    contact_control,
    insertion_probe,
    tactile_footprint,
    visible_alignment,
)
from robots.univtac.control import validate_command
from robots.univtac.perception import tactile_statistics
from rpent.dashboard.workbench import RunJournal, write_json
from rpent.session import EnvState
from rpent.tools import Tool, ToolResult, iter_tools, tool
from rpent.tools.base import MAX_TOOL_TEXT_BYTES
from rpent.tools.common import CommonTools
from rpent.tools.toolkit import Toolkit


class _CompactMoveResult(ToolResult):
    def to_text(self) -> str:
        text = json.dumps(
            self.data, separators=(",", ":"), allow_nan=False, default=str
        )
        return text if len(text) <= MAX_TOOL_TEXT_BYTES else super().to_text()


def _decode_depth_region(value: object) -> list[int] | None:
    if not isinstance(value, str):
        return None
    try:
        bounds = json.loads(value)
    except (ValueError, RecursionError):
        return None
    if (
        isinstance(bounds, list)
        and len(bounds) == 4
        and all(type(x) is int for x in bounds)
    ):
        return bounds
    return None


def memory_snapshot(root: Path) -> dict[str, str]:
    """Load only reviewed UTF-8 Markdown. Later reads use these exact contents."""
    root = root.resolve()
    if root.name != "univtac":
        raise ValueError("Select a dedicated UniVTAC corpus named univtac")
    paths = [root / "MEMORY.md"]
    for layer in ("global", "task-family", "task-specific"):
        folder = root / layer
        if folder.is_symlink():
            raise ValueError(f"Linked memory layer: {layer}")
        paths.extend(sorted(folder.rglob("*.md")))
    texts = {}
    for path in paths:
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"Expected a regular memory file: {path}")
        texts[path.relative_to(root).as_posix()] = path.read_bytes().decode("utf-8")
    return texts


def native_catalog(
    *,
    include_memory: bool = False,
    include_footprint: bool = False,
    include_centering: bool = False,
    include_probe: bool = False,
) -> list[dict]:
    result = []
    declarations = list(iter_tools(UniVTACToolkit)) + [CommonTools.finish]
    for declaration in declarations:
        if declaration.name == "read_text_file" and not include_memory:
            continue
        if declaration.name == "compare_tactile_footprint" and not include_footprint:
            continue
        if declaration.name == "plan_tube_centering" and not include_centering:
            continue
        if declaration.name == "probe_insertion" and not include_probe:
            continue
        source = inspect.getsource(declaration.handler)
        if declaration.name == "probe_insertion":
            source += (
                inspect.getsource(insertion_probe)
                + inspect.getsource(contact_control)
                + inspect.getsource(visible_alignment)
                + inspect.getsource(tactile_footprint)
            )
        if declaration.name == "plan_tube_centering":
            source += inspect.getsource(
                contact_control.tube_target
            ) + inspect.getsource(visible_alignment)
        if declaration.name == "compare_tactile_footprint":
            source += "\n" + inspect.getsource(tactile_footprint)
        result.append(
            {
                "id": f"native:{declaration.name}",
                "name": declaration.name,
                "origin": "native",
                "category": "control"
                if declaration.name in {"move_eef", "probe_insertion"}
                else "auxiliary"
                if declaration.name in {"finish", "read_text_file"}
                else "perception",
                "description": declaration.description,
                "parameters": declaration.input_schema,
                "version": hashlib.sha256(source.encode()).hexdigest(),
                "source": source,
                "required": declaration.name == "finish",
                "dependencies": ["move_eef"]
                if declaration.name == "probe_insertion"
                else [],
                "validation": "native",
                "input_contract": (
                    "One optional axial EEF probe from current public observations."
                    if declaration.name == "probe_insertion"
                    else "poses: 1..5 absolute Panda-hand targets in world coordinates; "
                    "each [x,y,z,qw,qx,qy,qz,gripper], metres, unit wxyz quaternion, "
                    "gripper 0 closed to 1 open. Short execution, not guaranteed arrival."
                    if declaration.name == "move_eef"
                    else "Frozen UniVTAC memory Markdown only."
                    if declaration.name == "read_text_file"
                    else "Recorded UniVTAC sensor data; no simulator object state."
                ),
                "example": None,
            }
        )
    return result


def validate_selection(selected, *, move_feedback="native"):
    """Check a frozen allowlist before starting the simulator or Docker."""
    if move_feedback not in {"native", "compact", "compact-tactile"}:
        raise ValueError("Unknown UniVTAC move feedback format")
    if move_feedback == "compact-tactile":
        native = {item["name"] for item in selected if item["origin"] == "native"}
        if not {"move_eef", "tactile_stats"} <= native:
            raise ValueError(
                "Batch tactile feedback requires native move_eef and tactile_stats"
            )
    catalog = {
        item["name"]: item
        for item in native_catalog(
            include_memory=True,
            include_footprint=True,
            include_centering=True,
            include_probe=True,
        )
    }
    names = [item["name"] for item in selected]
    if "finish" not in names or len(names) != len(set(names)):
        raise ValueError("Select finish and at most one version per tool")
    for item in selected:
        missing = set(item.get("dependencies", [])) - set(names)
        if missing:
            raise ValueError(f"Missing tool dependencies: {sorted(missing)}")
        if item["origin"] == "native":
            current = catalog.get(item["name"])
            if current is None or any(
                item.get(key) != current[key]
                for key in ("version", "source", "parameters", "description")
            ):
                raise ValueError(f"Native tool changed since selection: {item['name']}")
        elif item["origin"] == "generated":
            definition = {
                k: item[k] for k in ("name", "description", "parameters", "source")
            }
            validate_tools([definition])
            if item["version"] != digest([definition]):
                raise ValueError(
                    f"Generated tool version does not match source: {item['name']}"
                )
        else:
            raise ValueError("Tool origin must be native or generated")


class UniVTACToolkit(Toolkit):
    planner_tools_only = True
    model_request_timeout_s = 300.0

    def __init__(
        self,
        *,
        env,
        output_dir,
        dashboard_events,
        memory,
        selected=None,
        memory_digest=None,
        decode_json_depth_regions=False,
        move_feedback="native",
        contact_task=None,
        journal=None,
        sandbox_image="embodied-sensor:pilot",
    ):
        self.env = env
        self._decode_json_depth_regions = decode_json_depth_regions
        self._move_feedback = move_feedback
        self._contact_task = contact_task
        self._contact_lock = threading.RLock()
        self._centering_plan = None
        self._centering_move_accepted = False
        self.journal = journal or RunJournal(output_dir)
        self._capture_lock = threading.RLock()
        self._pending = []
        self._environment_stopped = False
        self._model_finish = None
        self._evaluator = {}
        super().__init__(
            dashboard_events=dashboard_events,
            state=EnvState(Path(output_dir)),
            memory=memory,
        )
        # Common file tools could expose evaluator artifacts in this directory.
        finish = self._tools["finish"]
        self._tools = {}
        self.add_tool(finish)
        self.add_tools(iter_tools(self))
        available = self._tools
        self._tools = {}
        self.selection = native_catalog() if selected is None else selected
        validate_selection(self.selection, move_feedback=move_feedback)
        if contact_task:
            contact_control.check_selection(self.selection, contact_task)
        self._memory_texts = {}
        if any(
            t["name"] == "read_text_file" and t["origin"] == "native"
            for t in self.selection
        ):
            self._memory_texts = memory_snapshot(memory.root)
            if digest(self._memory_texts) != memory_digest:
                raise ValueError("UniVTAC memory differs from the archived snapshot")
        self.sandbox = (
            Sandbox(sandbox_image)
            if any(t["origin"] == "generated" for t in self.selection)
            else None
        )
        for item in self.selection:
            if item["origin"] == "native":
                self.add_tool(available[item["name"]])
            else:
                definition = {
                    k: item[k] for k in ("name", "description", "parameters", "source")
                }
                self.add_tool(
                    Tool(
                        name=item["name"],
                        description=item["description"],
                        args_schema=_arguments_model(item["name"], item["parameters"]),
                        _input_schema=item["parameters"],
                        handler=partial(self._generated, definition),
                        readonly=True,
                    )
                )
        self._record(self.env.last_obs)
        self._update_evaluator()

    @tool(readonly=True)
    def read_text_file(self, path: str, max_chars: int = 40000) -> ToolResult:
        """Read the UniVTAC memory index or a reviewed Markdown leaf under its memory directory."""
        root = self.memory.root
        requested = Path(path)
        key = (
            requested.relative_to(root)
            if requested.is_absolute() and requested.is_relative_to(root)
            else requested
        )
        text = self._memory_texts.get(key.as_posix())
        if text is None:
            raise PermissionError("Only indexed UniVTAC memory files are readable")
        if max_chars < 1:
            raise ValueError("max_chars must be positive")
        content = text[:max_chars]
        if len(content) < len(text):
            content += (
                f"\n\n[TRUNCATED — file is {len(text)} chars, showed first {max_chars}]"
            )
        self.memory.record_read(root / key, content)
        return ToolResult(
            data={"path": str(root / key), "size": len(text), "content": content}
        )

    def _save_tree(self, value, prefix):
        if isinstance(value, np.ndarray):
            suffix = (
                ".png"
                if value.dtype == np.uint8
                and value.ndim == 3
                and value.shape[-1] in (3, 4)
                else ".npz"
            )
            name = prefix + suffix
            if self.state.save(name, value) is None:
                raise OSError(f"Failed to record sensor artifact: {name}")
            return {"artifact": name}
        if isinstance(value, dict):
            return {k: self._save_tree(v, f"{prefix}_{k}") for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._save_tree(v, f"{prefix}_{i}") for i, v in enumerate(value)]
        return value.item() if isinstance(value, np.generic) else value

    def _load_tree(self, value, step):
        if isinstance(value, dict):
            if set(value) == {"artifact"}:
                return self.state.load(value["artifact"], step=step)
            return {k: self._load_tree(v, step) for k, v in value.items()}
        if isinstance(value, list):
            return [self._load_tree(v, step) for v in value]
        return value

    def _tactile_previews(self, frame):
        """Keep native Taxim arrays; add RGB8 display copies without rescaling."""
        previews = {}
        for side in ("left", "right"):
            sensor = frame.get("tactile", {}).get(side, {})
            for kind in ("rgb", "reference_rgb"):
                if kind not in sensor:
                    continue
                raw = np.asarray(sensor[kind])
                name = f"sensor_tactile_{side}_{kind}.png"
                metadata = previews[name] = {
                    "source_artifact": f"sensor_tactile_{side}_{kind}"
                    + (".png" if raw.dtype == np.uint8 else ".npz"),
                    "source_dtype": str(raw.dtype),
                    "source_range": [0, 255],
                    "encoding": "RGB8 PNG",
                    "conversion": "clip to [0,255], round to nearest, cast uint8; no rescaling",
                }
                # Native Taxim defines RGB in [0,255], including float tensors.
                # A missing/invalid image must not become an invented black one.
                if raw.ndim != 3 or raw.shape[-1] != 3 or not np.isfinite(raw).all():
                    metadata["error"] = "Preview unavailable: expected finite HxWx3 RGB"
                    continue
                metadata["clipped_values"] = int(((raw < 0) | (raw > 255)).sum())
                if raw.dtype != np.uint8:
                    image = np.rint(np.clip(raw, 0, 255)).astype(np.uint8)
                    if self.state.save(name, image) is None:
                        raise OSError(f"Failed to record tactile preview: {name}")
        return previews

    def _record(
        self, observation, command=None, result=None, elapsed_s=None, publish=True
    ):
        # Only the simulator's explicit sensor contract is persisted here.
        keys = (
            "cameras",
            "tactile",
            "state",
            "timestamp",
            "simulation_time_s",
            "physics_dt",
            "control_step",
            "physics_step",
            "pose_frame",
            "eef_frame",
            "gripper_units",
        )
        frame = {k: observation[k] for k in keys if k in observation}
        state = {
            k: v.tolist() if isinstance(v, np.ndarray) else v
            for k, v in frame.get("state", {}).items()
        }
        with self.state.record_step(
            state=state, command=command, result=result, elapsed_s=elapsed_s
        ) as step:
            frame["step"] = step
            saved = self._save_tree(frame, "sensor")
            saved["image_previews"] = self._tactile_previews(frame)
            if self.state.save("sensor_frame.json", saved) is None:
                raise OSError("Failed to record sensor frame manifest")
        if publish:
            self._publish_step(self.state.get(step))
        return self._observation_result(step)

    def _observation_result(self, step):
        saved = self.state.load("sensor_frame.json", step=step)
        images, names = [], []
        for name in self.state.get(step).artifacts:
            if name.endswith(".png") and not name.endswith("_reference_rgb.png"):
                images.append(self.state.load_bytes(name, step=step))
                names.append(name)
        return ToolResult(
            data={
                "step": step,
                "state": self.state.get(step).state,
                "images": names,
                "sensors": saved,
                "control_result": self.state.get(step).result,
            },
            images=images,
        )

    def _frame(self, step=-1):
        record = self.state.get(step)
        return self._load_tree(
            self.state.load("sensor_frame.json", step=record.step_idx), record.step_idx
        )

    def _update_evaluator(self):
        self._evaluator = self.env.evaluator_state()
        self._environment_stopped |= bool(self._evaluator.get("done"))
        write_json(self.journal.root / "evaluator.json", self._evaluator)
        if self._evaluator.get("video_path"):
            video = Path(self._evaluator["video_path"]).resolve()
            destination = self.journal.root / "episode.mp4"
            if (
                video.is_relative_to(self.journal.root.resolve())
                and video.is_file()
                and not destination.exists()
            ):
                destination.symlink_to(video)

    @property
    def planner_stop_result(self):
        if self._model_finish is not None:
            return dict(self._model_finish)
        if self._environment_stopped:
            return {
                "_finish": True,
                "environment_stopped": True,
                "status": "stopped",
                "summary": "Environment episode ended.",
            }
        return None

    @tool(readonly=True)
    def observe(self) -> ToolResult:
        """Return the latest recorded camera/tactile images and measured hand pose without advancing physics."""
        with self._capture_lock:
            return self._observation_result(self.state.latest_record().step_idx)

    @tool(readonly=True)
    def read_image(self, name: str, step: int = -1) -> ToolResult:
        """Read an image listed in a recorded observation, including tactile reference images."""
        record = self.state.get(step)
        if name not in record.artifacts or not name.endswith(".png"):
            return ToolResult(data={"error": "Unknown recorded image"})
        return ToolResult(
            data={
                "step": record.step_idx,
                "artifact": name,
                "image_metadata": self.state.load(
                    "sensor_frame.json", step=record.step_idx
                )
                .get("image_previews", {})
                .get(name),
            },
            images=[self.state.load_bytes(name, step=record.step_idx)],
        )

    @tool(readonly=True)
    def plan_tube_centering(
        self,
        step: int,
        face_box_rc: list[int],
        aperture_box_rc: list[int],
        shaft_box_rc: list[int],
    ) -> ToolResult:
        """Compute one lateral move_eef target from the current wrist depth. Supply [top,left,bottom,right) boxes on the adjacent face, visible opening and shaft side. Copy the returned poses unchanged."""
        current = self.state.latest_record().step_idx
        if step != current:
            return ToolResult(
                data={
                    "error": "Select regions on the current wrist image.",
                    "step": current,
                }
            )
        result = contact_control.tube_target(
            self._frame(current),
            {
                "step": step,
                "face_box_rc": face_box_rc,
                "aperture_box_rc": aperture_box_rc,
                "shaft_box_rc": shaft_box_rc,
            },
        )
        return ToolResult(data=result)

    @tool
    def probe_insertion(
        self,
        step: int,
        face_box_rc: list[int],
        aperture_box_rc: list[int],
        shaft_box_rc: list[int],
    ) -> ToolResult:
        """Optionally test near completion: if aligned and supported, advance once by 4 mm; report measured tube progress or unknown. Use current wrist [top,left,bottom,right) boxes for adjacent face, mouth, and shaft side. Free move_eef remains available."""
        current = self.state.latest_record().step_idx
        if step != current or self._environment_stopped or self._model_finish:
            return ToolResult(
                data={
                    "dispatched": False,
                    "status": "unknown",
                    "step": current,
                    "reason": "requires current step of an active episode",
                }
            )
        before = self._frame(current)
        try:
            target, geometry = insertion_probe.prepare(
                self._frame(0), before, (face_box_rc, aperture_box_rc, shaft_box_rc)
            )
        except (KeyError, ValueError, np.linalg.LinAlgError) as exc:
            return ToolResult(
                data={
                    "dispatched": False,
                    "status": "unknown",
                    "step": current,
                    "reason": str(exc),
                }
            )
        move = self.move_eef([target])
        if move.is_error:
            return move
        commands = move.data.get("commands", [])
        evidence = {"status": "unknown", "reason": "target not accepted"}
        if (
            self._pending
            and len(commands) == 1
            and commands[0].get("exec_success") is True
        ):
            after = {**self._pending[-1], "step": current + 1}
            try:
                evidence = insertion_probe.feedback(before, after, geometry)
            except Exception as exc:
                # The EEF target has already been sent; preserve its receipt.
                evidence = {
                    "status": "unknown",
                    "reason": f"post-move measurement unavailable: {exc}",
                }
        move.data["probe"] = {**evidence, "dispatched": True, "target": target}
        return move

    def _contact_move_error(self, arguments):
        poses = arguments.get("poses") if isinstance(arguments, dict) else None
        if not isinstance(poses, list) or len(poses) != 1:
            return {"error": "Contact control requires one target per move_eef."}
        try:
            if np.asarray(poses[0]).shape != (8,):
                raise ValueError("Supply one flat eight-value target.")
            target = validate_command(poses[0])
        except (TypeError, ValueError) as error:
            return {"error": str(error)}
        latest = self.state.latest_record()
        if self._contact_task == "insert_tube" and not self._centering_move_accepted:
            plan = self._centering_plan
            if (
                not plan
                or plan.get("step") != latest.step_idx
                or not np.allclose(target, plan["poses"][0], rtol=0, atol=1e-6)
            ):
                return {
                    "error": "First call plan_tube_centering on the current image; copy the returned poses exactly.",
                    "step": latest.step_idx,
                }
        if self._contact_task == "pull_out_key" and contact_control.outward_pull(
            latest.state["eef_pose_wxyz"], target
        ):
            return contact_control.key_preflight(
                self._frame(0), self._frame(latest.step_idx)
            )
        return None

    @tool(readonly=True)
    def compare_tactile_footprint(
        self, reference_step: int = 0, step: int = -1
    ) -> ToolResult:
        """Compare bilateral optical-depth footprints between two recorded steps.

        Use a prepared or earlier reference and the latest (-1) or specified current
        observation. Reports visible area, normalized centroids, image-edge contact
        and area-ratio sensitivity. These image measurements cannot establish force,
        physical slip, rotational resistance or task success.
        """
        if reference_step < 0 or step < -1:
            raise ValueError("Use a nonnegative reference and a recorded current step")
        return ToolResult(
            data=tactile_footprint.compare(
                self._frame(reference_step), self._frame(step)
            )
        )

    @tool(readonly=True)
    def tactile_stats(self, step: int = -1) -> ToolResult:
        """Compute bilateral image change and marker displacement from one recorded frame.

        Reports image/reference difference and displacement in pixels, not force,
        contact success or insertion direction. Reference kind is explicit.
        """
        return ToolResult(data=tactile_statistics(self._frame(step)))

    @tool(readonly=True)
    def read_depth(
        self, camera: str, step: int = -1, region_rc: list[int] | None = None
    ) -> ToolResult:
        """Read a native metric depth map as an image, with optional exact raw pixel values.

        Select a recorded camera (head or wrist) and step (-1 is latest).
        The full native-resolution array is preserved in the returned NPZ artifact;
        the image is an 8-bit preview, not the raw array. Black is nearer, white
        farther within the reported range; magenta is invalid. For exact metres,
        request region_rc=[row_start,column_start,row_end,column_end], exclusive
        ends and at most 1024 pixels. No smoothing, resizing or 3D inference is
        applied. Region values are row-major; invalid depth is null.
        """
        import io

        from PIL import Image

        frame = self._frame(step)
        sensor = frame["cameras"].get(camera, {})
        if "depth" not in sensor:
            return ToolResult(data={"error": "Depth not recorded for this camera"})
        depth = np.asarray(sensor["depth"])
        plane = depth.squeeze()
        if plane.ndim != 2:
            raise ValueError("Expected a two-dimensional depth map")
        valid = np.isfinite(plane) & (plane > 0)
        low = float(plane[valid].min()) if valid.any() else None
        high = float(plane[valid].max()) if valid.any() else None
        preview = np.zeros((*plane.shape, 3), dtype=np.uint8)
        if low is not None and high > low:
            gray = np.rint((plane[valid] - low) / (high - low) * 255).astype(np.uint8)
            preview[valid] = gray[:, None]
        preview[~valid] = [255, 0, 255]
        data = {
            "step": frame["step"],
            "camera": camera,
            "raw_artifact": f"sensor_cameras_{camera}_depth.npz",
            "raw_shape": list(depth.shape),
            "raw_dtype": str(depth.dtype),
            "image_size": list(plane.shape),
            "depth_units": "m",
            "image_origin": "top_left",
            "pixel_order": "row,column",
            "preview_range_m": [low, high],
            "preview_encoding": "linear grayscale, near=0 far=255; constant valid depth=0; invalid=magenta",
            "invalid_pixels": int((~valid).sum()),
        }
        if region_rc is not None:
            if len(region_rc) != 4:
                raise ValueError("region_rc must contain four bounds")
            r0, c0, r1, c1 = region_rc
            if not (0 <= r0 < r1 <= plane.shape[0] and 0 <= c0 < c1 <= plane.shape[1]):
                raise ValueError("Region outside recorded depth resolution")
            if (r1 - r0) * (c1 - c0) > 1024:
                raise ValueError("Region must contain at most 1024 pixels")
            values = plane[r0:r1, c0:c1].astype(object)
            values[~valid[r0:r1, c0:c1]] = None
            data.update(region_rc=region_rc, raw_depth_m=values.tolist())
        image = io.BytesIO()
        Image.fromarray(preview).save(image, format="PNG")
        return ToolResult(data=data, images=[image.getvalue()])

    @tool(readonly=True)
    def depth_points(
        self, camera: str, pixels_rc: list[list[int]], step: int = -1
    ) -> ToolResult:
        """Read metric depth at up to 32 [row,column] pixels in a recorded camera's depth resolution."""
        if not 1 <= len(pixels_rc) <= 32:
            raise ValueError("Select 1..32 pixels")
        frame = self._frame(step)
        sensor = frame["cameras"][camera]
        if "depth" not in sensor:
            return ToolResult(data={"error": "Depth not recorded for this camera"})
        depth = np.asarray(sensor["depth"]).squeeze()
        if depth.ndim != 2:
            raise ValueError("Expected a two-dimensional depth map")
        values = []
        for pixel in pixels_rc:
            if len(pixel) != 2 or not (
                0 <= pixel[0] < depth.shape[0] and 0 <= pixel[1] < depth.shape[1]
            ):
                raise ValueError("Pixel outside recorded depth resolution")
            value = float(depth[tuple(pixel)])
            values.append(value if np.isfinite(value) and value > 0 else None)
        return ToolResult(
            data={
                "step": frame["step"],
                "camera": camera,
                "image_size": list(depth.shape),
                "pixels_rc": pixels_rc,
                "depth_m": values,
                "calibration": {
                    key: value.tolist() if isinstance(value, np.ndarray) else value
                    for key, value in sensor["calibration"].items()
                }
                if "calibration" in sensor
                else "not_recorded",
            }
        )

    @tool
    def move_eef(self, poses: list[list[float]]) -> ToolResult:
        """Execute 1..5 absolute world-frame Panda-hand targets briefly, then observe actual motion.

        Each target is [x,y,z,qw,qx,qy,qz,gripper]: metres, unit wxyz quaternion,
        gripper 0 closed to 1 open. Local IK bounds joint changes. This is
        position control, not force control or a collision-free path guarantee.
        An accepted target directly applies two IK joint-position updates over
        at most two 120 Hz physics steps (normally 16.7 ms), without extra
        settling. IK rejection advances no physics. Model thinking and observe
        do not advance physics either. Use small increments during contact;
        accurate hand arrival does not establish object progress or stability.
        """
        if self._model_finish is not None:
            return ToolResult(data={"error": "Model already finished this episode"})
        if self._environment_stopped:
            return ToolResult(data={"error": "Environment episode ended"})
        if not 1 <= len(poses) <= 5:
            raise ValueError("Supply 1..5 target poses")
        self.raise_if_cancelled()
        observations, _, terminated, truncated, info = self.env.chunk_step(
            poses, return_all_frames=True
        )
        self._pending = (
            observations if isinstance(observations, list) else [observations]
        )
        self._environment_stopped = bool(terminated or truncated)
        return ToolResult(data=info)

    def get_env_state(self, *, command, result, elapsed_s):
        if command.get("action") == "probe_insertion" and not self._pending:
            return ToolResult(data=result)
        with self._capture_lock:
            include_touch = (
                bool(self._pending)
                and self._move_feedback == "compact-tactile"
                and command.get("action") == "move_eef"
            )
            batch_touch = []
            observations = self._pending or [self.env.get_observation()]
            self._pending = []
            for index, observation in enumerate(observations):
                last = self._record(
                    observation,
                    command=command if index == 0 else None,
                    result=result,
                    elapsed_s=elapsed_s if index == 0 else None,
                    publish=index < len(observations) - 1,
                )
                if include_touch:
                    step = last.data["step"]
                    try:
                        stats = tactile_statistics(
                            {"step": step, "tactile": observation.get("tactile", {})}
                        )
                        json.dumps(stats, allow_nan=False)
                    except (TypeError, ValueError) as error:
                        stats = {"step": step, "error": str(error)}
                    batch_touch.append(stats)
            if batch_touch:
                last.data["batch_tactile_stats"] = batch_touch
            self._update_evaluator()
            return last

    def _generated(self, definition, **params):
        params = {k: v for k, v in params.items() if v is not _OMITTED}
        with self._capture_lock:
            frames = [self._frame(r.step_idx) for r in self.state.records()[-4:]]
        self.journal.append(
            "generated_input",
            {
                "name": definition["name"],
                "steps": [f["step"] for f in frames],
                "params": params,
                "sandbox_image": self.sandbox.image,
            },
        )
        return ToolResult(data=self.sandbox.run(definition, params, frames))

    def execute_tool(self, name, input_dict):
        if self._contact_task:
            with self._contact_lock:
                return self._dispatch(name, input_dict)
        return self._dispatch(name, input_dict)

    def _dispatch(self, name, input_dict):
        call_id, started = uuid.uuid4().hex, time.monotonic()
        self.journal.append(
            "tool_request", {"call_id": call_id, "name": name, "arguments": input_dict}
        )
        if (
            self._decode_json_depth_regions
            and name == "read_depth"
            and isinstance(input_dict, dict)
        ):
            bounds = _decode_depth_region(input_dict.get("region_rc"))
            if bounds is not None:
                input_dict = {**input_dict, "region_rc": bounds}
                self.journal.append(
                    "depth_region_decoded", {"call_id": call_id, "region_rc": bounds}
                )
        rejection = None
        if self._contact_task and name == "move_eef":
            rejection = self._contact_move_error(input_dict)
        elif (
            self._contact_task
            and name == "finish"
            and not self._environment_stopped
            and isinstance(input_dict, dict)
            and str(input_dict.get("status")).strip().lower() == "success"
        ):
            rejection = {
                "error": "The environment is still active. Inspect object progress and continue, or report failure/stuck if recovery is impossible."
            }
        if rejection:
            result = ToolResult(
                data={**rejection, "contact_control": "withheld", "dispatched": False}
            )
        else:
            result = super().execute_tool(name, input_dict)
        if self._contact_task == "insert_tube":
            if name == "plan_tube_centering":
                self._centering_plan = (
                    result.data if result.data.get("status") == "measured" else None
                )
            elif (
                name == "move_eef"
                and not self._centering_move_accepted
                and not result.is_error
            ):
                receipt = result.data.get("control_result", {}).get("commands", [])
                self._centering_move_accepted = (
                    len(receipt) == 1 and receipt[0].get("exec_success") is True
                )

        if name == "probe_insertion" and (result.data.get("control_result") or {}).get(
            "probe"
        ):
            receipt = result.data["control_result"]
            result = ToolResult(
                data={
                    "step": result.data["step"],
                    **receipt["probe"],
                    "commands": receipt["commands"],
                },
                images=result.images,
            )
        if self._move_feedback != "native" and name in {"move_eef", "probe_insertion"}:
            result = _CompactMoveResult(data=result.data, images=result.images)
        self.journal.append(
            "tool_response",
            {
                "call_id": call_id,
                "name": name,
                "result": result.data,
                "images": result.images,
                "elapsed_s": time.monotonic() - started,
            },
        )
        if (
            name == "finish"
            and result.data.get("_finish")
            and self._model_finish is None
        ):
            self._model_finish = dict(result.data)
        if any(
            t["name"] == name and t["origin"] == "generated" for t in self.selection
        ):
            with self.journal.lock:
                path = self.journal.root / "tool-invocations.json"
                versions = json.loads(path.read_text()) if path.exists() else []
                versions += [t["version"] for t in self.selection if t["name"] == name]
                write_json(path, sorted(set(versions)))
        return result

    def solved(self) -> bool:
        return bool(self._evaluator.get("official_success", False))

    def close(self) -> None:
        super().close()
        self.env.close()
