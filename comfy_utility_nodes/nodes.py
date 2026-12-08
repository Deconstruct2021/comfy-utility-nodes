"""ComfyUI nodes. File rules live in the sibling modules so tests need no ComfyUI."""

from __future__ import annotations

import json
import operator
import os
import re
from pathlib import PurePosixPath

from comfy_utility_nodes.counter import allocate_counter
from comfy_utility_nodes.errors import UtilityNodeError
from comfy_utility_nodes.files import (
    default_output_directory,
    plan_outputs,
    publish_new_file,
    remove_created,
    resolve_under,
)
from comfy_utility_nodes.filenames import (
    format_template,
    local_now,
    reject_unsafe_fragment,
    render_component,
    render_relative,
    time_tokens_present,
)
from comfy_utility_nodes.imaging import (
    encode_image,
    image_shape,
    iter_batch,
    read_image_size,
    write_image,
)
from comfy_utility_nodes.sequence import SequenceError, plan_sequence
from comfy_utility_nodes.sidecar import (
    SidecarError,
    build_record,
    timestamp_for,
    write_sidecars,
)

_INT = {"min": 0, "max": 2**31 - 1, "step": 1}
_SEED = {"default": 0, "min": 0, "max": 0xFFFFFFFFFFFFFFFF, "control_after_generate": True}
_FRAME_DIGITS = re.compile(r"(\d+)(\.[^.]+)$")


class SmartSaveImage:
    """Save a batch with a filename template. Existing files are left untouched."""

    CATEGORY = "utility/io"
    DESCRIPTION = "Save images with a template filename under the ComfyUI output directory."
    RETURN_TYPES = ("STRING", "STRING", "INT", "INT")
    RETURN_NAMES = ("paths", "directory", "count", "next_counter")
    OUTPUT_TOOLTIPS = (
        "Relative paths that were written or kept, one per line.",
        "Folder relative to the ComfyUI output directory.",
        "How many files this run wrote.",
        "Counter plus the number of images. The Counter node does not advance by this on its own.",
    )
    FUNCTION = "save"
    OUTPUT_NODE = True
    SEARCH_ALIASES = ["save", "batch save", "filename", "template"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE", {"tooltip": "Images to save. A batch uses one file per image."}),
                "filename": (
                    "STRING",
                    {
                        "default": "{project}/{shot}/{date}_{shot}_{counter:04}",
                        "multiline": True,
                        "tooltip": "Relative template. Tokens: {project} {shot} {seed} {counter:04} {batch:02} {width} {height} {date} {time}. Do not add an extension.",
                    },
                ),
                "project": ("STRING", {"default": "project", "tooltip": "Replaces {project}. Slashes create folders."}),
                "shot": ("STRING", {"default": "shot", "tooltip": "Replaces {shot}."}),
                "seed": ("INT", {**_SEED, "tooltip": "Replaces {seed}. Connect the sampler seed to keep them the same."}),
                "counter": ("INT", {**_INT, "default": 1, "tooltip": "Replaces {counter}. Each image in the batch uses the next integer."}),
                "extension": (["png", "tiff16"], {"tooltip": "png is 8-bit. tiff16 is uncompressed 16-bit TIFF."}),
                "on_exists": (
                    ["fail", "unique_suffix", "skip"],
                    {"tooltip": "fail stops before writing. unique_suffix adds _2, _3. skip leaves the existing file."},
                ),
                "embed_workflow": (
                    "BOOLEAN",
                    {
                        "default": True,
                        "tooltip": "Store the ComfyUI prompt in PNG text chunks. Ignored for TIFF and when ComfyUI metadata is disabled.",
                    },
                ),
            },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def save(
        self,
        images,
        filename,
        project,
        shot,
        seed,
        counter,
        extension,
        on_exists,
        embed_workflow,
        prompt=None,
        extra_pnginfo=None,
    ):
        ext, bit_depth, kind = _extension(extension)
        frames = list(iter_batch(images))
        shapes = [image_shape(frame) for frame in frames]
        now = local_now()
        start = _as_int(counter, "counter")
        relatives = []
        for index, (width, height, _channels) in enumerate(shapes):
            relatives.append(
                render_relative(
                    filename,
                    {
                        "project": project,
                        "shot": shot,
                        "seed": _as_int(seed, "seed"),
                        "counter": start + index,
                        "batch": index + 1,
                        "width": width,
                        "height": height,
                    },
                    now=now,
                    extension=ext,
                )
            )
        metadata = _workflow_metadata(prompt, extra_pnginfo, embed_workflow and kind == "png")
        planned, written = _write_frames(
            frames,
            plan_outputs(default_output_directory(), relatives, on_exists),
            bit_depth,
            kind,
            metadata,
        )
        paths = [item.relative for item in planned]
        return _saved(paths, written, start + len(frames))


class ImageSequenceSave:
    """Save a batch as one zero-padded image sequence in its own folder."""

    CATEGORY = "utility/io"
    DESCRIPTION = "Save a zero-padded image sequence for DaVinci Resolve and other NLEs."
    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING", "INT", "INT")
    RETURN_NAMES = ("directory", "first_frame", "paths", "pattern", "start_frame", "count")
    OUTPUT_TOOLTIPS = (
        "Sequence folder, relative to the ComfyUI output directory.",
        "First frame, relative to the ComfyUI output directory.",
        "Every frame path, one per line.",
        "Printf-style pattern, for notes. Resolve imports the folder, not this pattern.",
        "Frame number of the first file.",
        "How many files this run wrote.",
    )
    FUNCTION = "save"
    OUTPUT_NODE = True
    SEARCH_ALIASES = ["sequence", "frames", "resolve", "nle", "tiff"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE", {"tooltip": "Frames in order. Every frame must share one resolution."}),
                "folder": (
                    "STRING",
                    {
                        "default": "{project}/{shot}",
                        "tooltip": "Folder template under the output directory. One folder per shot keeps the sequence intact.",
                    },
                ),
                "name": (
                    "STRING",
                    {
                        "default": "plate",
                        "tooltip": "Filename prefix only. The node writes prefix_000001.png and does not let the padding change width.",
                    },
                ),
                "project": ("STRING", {"default": "project", "tooltip": "Replaces {project} in the folder or name."}),
                "shot": ("STRING", {"default": "shot", "tooltip": "Replaces {shot}."}),
                "seed": ("INT", {**_SEED, "tooltip": "Replaces {seed} when the folder or name uses it."}),
                "start_frame": ("INT", {**_INT, "default": 1, "tooltip": "First frame number. 1 and 1001 are both common."}),
                "padding": ("INT", {**_INT, "default": 6, "min": 1, "max": 10, "tooltip": "Digits in the frame number. 6 writes 000001. Extra digits raise instead of growing."}),
                "separator": (["_", "."], {"tooltip": "Character before the frame number. Underscore matches plate_000001.png."}),
                "extension": (["png", "tiff16"], {"tooltip": "png is 8-bit. tiff16 is uncompressed 16-bit TIFF."}),
                "on_exists": (
                    ["fail", "unique_suffix"],
                    {"tooltip": "fail writes nothing if any frame exists. unique_suffix renames the whole prefix so the padding stays aligned."},
                ),
                "embed_workflow": (
                    "BOOLEAN",
                    {
                        "default": False,
                        "tooltip": "Store the ComfyUI prompt in every PNG. Leave this off for long sequences and use Metadata Sidecar.",
                    },
                ),
            },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def save(
        self,
        images,
        folder,
        name,
        project,
        shot,
        seed,
        start_frame,
        padding,
        separator,
        extension,
        on_exists,
        embed_workflow,
        prompt=None,
        extra_pnginfo=None,
    ):
        ext, bit_depth, kind = _extension(extension)
        frames = list(iter_batch(images))
        shapes = [image_shape(frame) for frame in frames]
        if len(set(shapes)) != 1:
            raise SequenceError("every frame in a sequence must share the same resolution and channel count")
        width, height, _channels = shapes[0]
        now = local_now()
        values = {
            "project": project,
            "shot": shot,
            "seed": _as_int(seed, "seed"),
            "width": width,
            "height": height,
        }
        root = default_output_directory()
        planned = plan_sequence(
            root,
            render_relative(folder, values, now=now),
            render_component(name, values, now=now),
            _as_int(start_frame, "start_frame"),
            len(frames),
            _as_int(padding, "padding"),
            ext,
            separator,
            on_exists,
        )
        metadata = _workflow_metadata(prompt, extra_pnginfo, embed_workflow and kind == "png")
        planned, written = _write_frames(frames, planned, bit_depth, kind, metadata)
        paths = [item.relative for item in planned]
        directory = _common_directory(paths)
        return {
            "ui": {"images": _ui_images(paths)},
            "result": (
                directory,
                paths[0],
                "\n".join(paths),
                _sequence_pattern(paths[0]),
                _as_int(start_frame, "start_frame"),
                written,
            ),
        }


class MetadataSidecar:
    """Write a JSON sidecar, an optional text summary, and an optional CSV log row."""

    CATEGORY = "utility/io"
    DESCRIPTION = "Write prompt, seed, and sampler details next to a saved image."
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("json_paths", "txt_paths", "csv_path")
    OUTPUT_TOOLTIPS = (
        "JSON sidecars written this run, one relative path per line.",
        "Text sidecars written this run, or an empty string when text is off.",
        "CSV log relative path, or an empty string when the log is off.",
    )
    FUNCTION = "export"
    OUTPUT_NODE = True
    SEARCH_ALIASES = ["metadata", "json", "csv", "sidecar", "prompt"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "file_path": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": True,
                        "tooltip": "Relative image path from Smart Save or Image Sequence Save. One path per line.",
                    },
                ),
                "prompt": ("STRING", {"default": "", "multiline": True, "tooltip": "Prompt text stored in the sidecar."}),
                "negative": ("STRING", {"default": "", "multiline": True, "tooltip": "Negative prompt. Leave empty if you did not use one."}),
                "seed": ("INT", {"default": 0, "min": 0, "max": 0xFFFFFFFFFFFFFFFF, "tooltip": "Connect the same seed the sampler used."}),
                "steps": ("INT", {**_INT, "default": 20, "tooltip": "Sampler steps."}),
                "cfg": ("FLOAT", {"default": 7.0, "min": 0.0, "max": 1000.0, "step": 0.1, "tooltip": "Classifier-free guidance scale."}),
                "sampler": ("STRING", {"default": "", "tooltip": "Sampler name."}),
                "model": ("STRING", {"default": "", "tooltip": "Model file name."}),
                "width": ("INT", {**_INT, "default": 0, "tooltip": "Width in pixels. Leave width and height at 0 to read them from the file."}),
                "height": ("INT", {**_INT, "default": 0, "tooltip": "Height in pixels. Leave both at 0 to read them from the file."}),
                "project": ("STRING", {"default": "", "tooltip": "Stored in the sidecar and the CSV log."}),
                "shot": ("STRING", {"default": "", "tooltip": "Stored in the sidecar and the CSV log."}),
                "write_txt": ("BOOLEAN", {"default": True, "tooltip": "Also write a one-field-per-line text file."}),
                "append_csv": ("BOOLEAN", {"default": False, "tooltip": "Append one row per image to the CSV log."}),
                "csv_path": (
                    "STRING",
                    {
                        "default": "comfy_utility_nodes/renders.csv",
                        "tooltip": "CSV path relative to the output directory. Used only when append csv is on.",
                    },
                ),
                "on_exists": (
                    ["fail", "unique_suffix"],
                    {"tooltip": "fail leaves an existing sidecar untouched. unique_suffix writes name_2.json."},
                ),
            },
        }

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("nan")

    def export(
        self,
        file_path,
        prompt,
        negative,
        seed,
        steps,
        cfg,
        sampler,
        model,
        width,
        height,
        project,
        shot,
        write_txt,
        append_csv,
        csv_path,
        on_exists,
    ):
        lines = _path_lines(file_path)
        root = default_output_directory()
        now = local_now()
        stamp = timestamp_for(now)
        width_value = _as_int(width, "width")
        height_value = _as_int(height, "height")
        if (width_value == 0) != (height_value == 0):
            raise SidecarError("set both width and height, or leave both at 0 to read them from the file")
        records = []
        for line in lines:
            reject_unsafe_fragment(line, "file_path")
            relative = render_relative(line, {}, now=now)
            destination = resolve_under(root, relative)
            if not destination.is_file():
                raise SidecarError(f"image does not exist yet: {relative}")
            if width_value == 0:
                image_width, image_height = read_image_size(destination)
            else:
                image_width, image_height = width_value, height_value
            records.append(
                build_record(
                    file=relative,
                    prompt=prompt,
                    negative=negative,
                    seed=_as_int(seed, "seed"),
                    steps=_as_int(steps, "steps"),
                    cfg=cfg,
                    sampler=sampler,
                    model=model,
                    width=image_width,
                    height=image_height,
                    timestamp=stamp,
                    project=project,
                    shot=shot,
                )
            )
        written = write_sidecars(
            root,
            records,
            write_txt=bool(write_txt),
            csv_relative=csv_path if append_csv else None,
            on_exists=on_exists,
            now=now,
        )
        return {
            "result": (
                "\n".join(written["json_paths"]),
                "\n".join(written["txt_paths"]),
                written["csv_path"],
            )
        }


class StringTemplate:
    """Fill a filename or label template with the same tokens the save nodes use."""

    CATEGORY = "utility/text"
    DESCRIPTION = "Fill a filename template. Path mode sanitises the result for Windows."
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)
    FUNCTION = "format_string"
    OUTPUT_NODE = False
    SEARCH_ALIASES = ["template", "filename", "string", "format"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "template": (
                    "STRING",
                    {
                        "default": "{project}/{shot}/{date}_{counter:04}",
                        "multiline": True,
                        "tooltip": "Tokens: {project} {shot} {name} {extra} {seed} {counter:04} {width} {height} {date} {time}. {{ and }} are literal braces.",
                    },
                ),
                "mode": (["path", "text"], {"tooltip": "path sanitises for a filename. text leaves characters as they are."}),
                "project": ("STRING", {"default": "project", "tooltip": "Replaces {project}."}),
                "shot": ("STRING", {"default": "shot", "tooltip": "Replaces {shot}."}),
                "name": ("STRING", {"default": "", "tooltip": "Replaces {name}."}),
                "extra": ("STRING", {"default": "", "tooltip": "Replaces {extra}."}),
                "seed": ("INT", {**_INT, "default": 0, "tooltip": "Replaces {seed}."}),
                "counter": ("INT", {**_INT, "default": 1, "tooltip": "Replaces {counter}."}),
                "width": ("INT", {**_INT, "default": 0, "tooltip": "Replaces {width}."}),
                "height": ("INT", {**_INT, "default": 0, "tooltip": "Replaces {height}."}),
            },
        }

    @classmethod
    def IS_CHANGED(cls, template="", **kwargs):
        if not isinstance(template, str) or time_tokens_present(template):
            return float("nan")
        return "stable"

    def format_string(
        self,
        template,
        mode,
        project="project",
        shot="shot",
        name="",
        extra="",
        seed=0,
        counter=1,
        width=0,
        height=0,
    ):
        now = local_now()
        values = {
            "project": project,
            "shot": shot,
            "name": name,
            "extra": extra,
            "seed": _as_int(seed, "seed"),
            "counter": _as_int(counter, "counter"),
            "batch": 1,
            "width": _as_int(width, "width"),
            "height": _as_int(height, "height"),
        }
        if mode == "path":
            text = render_relative(template, values, now=now)
        elif mode == "text":
            text = format_template(template, values, now=now)
        else:
            raise UtilityNodeError("mode must be path or text")
        return (text,)


class FilenameCounter:
    """Persist a counter in the output directory so the next run continues."""

    CATEGORY = "utility/text"
    DESCRIPTION = "Count renders and remember the number under the output directory."
    RETURN_TYPES = ("INT", "STRING")
    RETURN_NAMES = ("value", "padded")
    FUNCTION = "next_count"
    OUTPUT_NODE = False
    SEARCH_ALIASES = ["counter", "index", "number", "filename"]

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "name": ("STRING", {"default": "main", "tooltip": "Counter file name. Different names count separately."}),
                "start": ("INT", {**_INT, "default": 1, "tooltip": "Used when the counter file does not exist yet, and when mode is reset."}),
                "step": ("INT", {**_INT, "default": 1, "min": 1, "tooltip": "Added after each increment. For a batch, set this to the batch size if the template uses {counter}."}),
                "padding": ("INT", {**_INT, "default": 4, "min": 1, "max": 10, "tooltip": "Digits in the padded string output."}),
                "mode": (["increment", "read", "reset"], {"tooltip": "increment returns the current value and stores the next. read does not write. reset stores start."}),
                "subfolder": (
                    "STRING",
                    {
                        "default": "comfy_utility_nodes/counters",
                        "tooltip": "Folder under the output directory where the counter file is stored.",
                    },
                ),
            },
        }

    @classmethod
    def IS_CHANGED(cls, name="main", mode="increment", subfolder="comfy_utility_nodes/counters", **kwargs):
        if mode != "read":
            return float("nan")
        try:
            from comfy_utility_nodes.counter import counter_relative

            path = resolve_under(
                default_output_directory(),
                counter_relative(subfolder if isinstance(subfolder, str) else "comfy_utility_nodes/counters", name if isinstance(name, str) else "main"),
            )
        except Exception:
            return float("nan")
        if not path.exists():
            return "missing"
        stat = path.stat()
        return f"{stat.st_mtime_ns}:{stat.st_size}"

    def next_count(self, name, start, step, padding, mode, subfolder):
        value, padded, _relative = allocate_counter(
            default_output_directory(),
            subfolder,
            name,
            start=_as_int(start, "start"),
            step=_as_int(step, "step"),
            mode=mode,
            padding=_as_int(padding, "padding"),
        )
        return (value, padded)


def _write_frames(frames, planned, bit_depth, kind, metadata):
    root = default_output_directory()
    created = []
    written = 0
    try:
        for frame, item in zip(frames, planned, strict=True):
            if item.skip:
                continue
            raw, width, height, channels = encode_image(frame, bit_depth)
            publish_new_file(
                root,
                item.destination,
                item.relative,
                lambda path, raw=raw, width=width, height=height, channels=channels: write_image(
                    path, raw, width, height, channels, kind, metadata
                ),
            )
            created.append(item.destination)
            written += 1
    except Exception:
        remove_created(created)
        raise
    return planned, written


def _saved(paths, written, next_counter):
    return {
        "ui": {"images": _ui_images(paths)},
        "result": ("\n".join(paths), _common_directory(paths), written, next_counter),
    }


def _extension(name: str):
    if name == "png":
        return "png", 8, "png"
    if name == "tiff16":
        return "tiff", 16, "tiff16"
    raise UtilityNodeError("extension must be png or tiff16")


def _workflow_metadata(prompt, extra, enabled: bool):
    if not enabled or not _metadata_allowed():
        return None
    try:
        info = {}
        if prompt is not None:
            info["prompt"] = json.dumps(prompt, ensure_ascii=False)
        if isinstance(extra, dict):
            for key, value in extra.items():
                info[str(key)] = json.dumps(value, ensure_ascii=False)
    except TypeError as exc:
        raise UtilityNodeError(
            "could not store workflow metadata in the PNG. Turn off embed workflow to save the image."
        ) from exc
    return info or None


def _metadata_allowed() -> bool:
    try:
        from comfy.cli_args import args
    except Exception:
        return True
    return not bool(getattr(args, "disable_metadata", False))


def _ui_images(paths: list[str]) -> list[dict]:
    items = []
    for relative in paths:
        path = PurePosixPath(relative)
        parent = "" if str(path.parent) == "." else str(path.parent).replace("/", os.sep)
        items.append({"filename": path.name, "subfolder": parent, "type": "output"})
    return items


def _common_directory(paths: list[str]) -> str:
    if not paths:
        return ""
    parents = [PurePosixPath(path).parent.as_posix() for path in paths]
    common = parents[0]
    for parent in parents[1:]:
        while common not in {".", ""} and parent != common and not parent.startswith(common + "/"):
            common = PurePosixPath(common).parent.as_posix()
    if common in {".", ""}:
        return ""
    return common


def _sequence_pattern(first_relative: str) -> str:
    path = PurePosixPath(first_relative)
    match = _FRAME_DIGITS.search(path.name)
    if match is None:
        return first_relative
    pattern_name = path.name[: match.start(1)] + f"%0{len(match.group(1))}d" + match.group(2)
    if str(path.parent) == ".":
        return pattern_name
    return f"{path.parent.as_posix()}/{pattern_name}"


def _path_lines(text: str) -> list[str]:
    if not isinstance(text, str):
        raise SidecarError("file path must be text")
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        item = line.strip()
        if item:
            lines.append(item)
    if not lines:
        raise SidecarError("file path is empty")
    return lines


def _as_int(value, label: str) -> int:
    if isinstance(value, bool):
        raise UtilityNodeError(f"{label} must be an integer")
    try:
        return operator.index(value)
    except TypeError as exc:
        raise UtilityNodeError(f"{label} must be an integer") from exc


NODE_CLASS_MAPPINGS = {
    "CUN_SmartSaveImage": SmartSaveImage,
    "CUN_ImageSequenceSave": ImageSequenceSave,
    "CUN_MetadataSidecar": MetadataSidecar,
    "CUN_StringTemplate": StringTemplate,
    "CUN_FilenameCounter": FilenameCounter,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "CUN_SmartSaveImage": "Smart Save Image",
    "CUN_ImageSequenceSave": "Image Sequence Save",
    "CUN_MetadataSidecar": "Metadata Sidecar",
    "CUN_StringTemplate": "String Template",
    "CUN_FilenameCounter": "Filename Counter",
}
