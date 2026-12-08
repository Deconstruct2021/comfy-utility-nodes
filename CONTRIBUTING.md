# Contributing

Thanks for looking at a bug or a patch. The pack is a small public helper. Keep it that way.

## Tests

```bash
python -m pip install pytest pillow numpy
python -m pytest
```

ComfyUI does not need to be installed. Template, padding, path, sidecar, and counter tests use the standard library. Image tests use Pillow and NumPy, which ComfyUI already ships for real saves.

GitHub Actions runs the same `pytest` command on Windows, macOS, and Linux (Python 3.10 and 3.12).

## What a change should keep

- No network calls, telemetry, accounts, or paid APIs.
- No new required dependency. ComfyUI provides Pillow and NumPy.
- Saves stay under the ComfyUI output directory. Reject `..`, drive letters, and UNC paths.
- Never overwrite an existing image, sidecar, or sequence frame. `fail` is the default.
- Sanitise every saved name for Windows, including when the node runs on macOS or Linux.
- Sequence frame numbers stay fixed-width. If a number does not fit, fail before writing.
- Node ids (`CUN_...`) are part of saved workflows. Add a new id rather than renaming one.
- Keep `pyproject.toml` `version` and `comfy_utility_nodes/__version__` the same.

## Do not put private material in the tree

No machine names, hardware notes, internal project or tool names, real prompts, model lists, personal paths, emails, or other personal details in code, tests, fixtures, docs, or commit messages. Examples stay generic (`project`, `shot`, `plate`, `prompt text`). The author line is `Deconstruct`.

## Version numbers

`0.1.x` can fix bugs and add optional behaviour. Breaking a node id, a template token, or a sidecar field is a new minor version while the pack is still `0.x`, and it should be called out in the README.
