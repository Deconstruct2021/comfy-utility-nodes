# comfy-utility-nodes

Small ComfyUI nodes for saving images with stable names, writing image sequences an NLE can import as one clip, and storing render details beside the files.

This is a public MIT-licensed community pack. It makes no network calls, sends no telemetry, and adds no Python dependencies. ComfyUI already provides Pillow and NumPy.

Version 0.1.0 writes only inside ComfyUI's output directory (the folder from `--output-directory`, or the default `output` folder). Paths you get back are relative to that directory, with forward slashes.

## Install

Restart ComfyUI after either install.

### ComfyUI Manager

The pack is not published to the Registry yet. In Manager, use **Install via Git URL**:

```text
https://github.com/Deconstruct2021/comfy-utility-nodes
```

After a Registry publish, Manager can also find it as **Utility Nodes**. Before that publish, confirm `PublisherId` in `pyproject.toml` (it is already `deconstruct`) matches the publisher id on the [Comfy Registry](https://registry.comfy.org/).

### Git

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/Deconstruct2021/comfy-utility-nodes.git
```

No `pip install` step. The folder name can stay `comfy-utility-nodes`.

## Nodes

| Node | Category | What it writes |
| --- | --- | --- |
| Smart Save Image | `utility/io` | One file per image, from a filename template |
| Image Sequence Save | `utility/io` | `prefix_000001.png` frames in one folder |
| Metadata Sidecar | `utility/io` | `.json`, optional `.txt`, optional CSV row |
| String Template | `utility/text` | No file. Fills the same kind of template |
| Filename Counter | `utility/text` | A counter file under the output directory |

Class ids are `CUN_SmartSaveImage`, `CUN_ImageSequenceSave`, `CUN_MetadataSidecar`, `CUN_StringTemplate`, and `CUN_FilenameCounter`. Those ids are what saved workflows store.

Save and sidecar nodes run on every queue. A second run with the same name stops, by default, instead of replacing the file.

## Filename tokens

Smart Save Image accepts every token below except `{name}` and `{extra}`. Image Sequence Save accepts `{project}`, `{shot}`, `{seed}`, `{width}`, `{height}`, and the date and time tokens, in the folder and the prefix. String Template accepts the full list.

| Token | Value |
| --- | --- |
| `{project}` `{shot}` `{name}` `{extra}` | The matching text fields. `{name}` and `{extra}` are on String Template. |
| `{seed}` | Seed integer |
| `{counter}` | Counter integer. In a batch, Smart Save adds the image index, so 7 then 8 then 9 |
| `{counter:04}` | Same number, zero-padded. The width does not grow; 10000 with `:04` is an error |
| `{batch}` `{batch:02}` | 1-based index inside this batch |
| `{width}` `{height}` | Pixel size. In a sequence every frame must match |
| `{date}` | Local date `YYYY-MM-DD` |
| `{time}` | Local time `HHMMSS` (no colon, so Windows accepts it) |
| `{year}` `{month}` `{day}` `{hour}` `{minute}` `{second}` | Parts of that same local time |
| `{{` `}}` | A literal brace |

Slashes in `{project}` or `{shot}` create folders. `..`, drive letters, and UNC paths are rejected. On every OS the pack also replaces characters Windows forbids (`<>:"/\|?*` and controls), strips trailing dots and spaces, and renames reserved device names (`CON`, `NUL`, `COM1`, `LPT1`, and the rest) so the file still saves.

The extension widget chooses `.png` or `.tiff`. Leave the extension out of the template.

### Example filenames

Template `{project}/{shot}/{date}_{shot}_{counter:04}` with project `project`, shot `shot`, and counter `7`, saved as PNG on 7 Dec 2026:

```text
project/shot/2026-12-07_shot_0007.png
```

Template `{project}/{shot}/{width}x{height}_{seed}` for a 1280×720 image, seed 42:

```text
project/shot/1280x720_42.png
```

A batch of two with `{shot}_{counter:04}` and counter `3`:

```text
shot_0003.png
shot_0004.png
```

`{shot}` of `shot:01` is saved as `shot_01`, including on macOS and Linux.

String Template has two modes. **path** runs the same sanitiser. **text** only fills tokens, so a label can keep characters you would not put in a file name.

## Image sequence

Image Sequence Save writes a fixed-width sequence in one folder:

```text
project/shot/plate_000001.png
project/shot/plate_000002.png
project/shot/plate_000003.png
```

That name is the default folder `{project}/{shot}`, prefix `plate`, start frame 1, padding 6, underscore. Padding 6 and start frame 1001 looks like `plate_001001.tiff`. A dot separator writes `plate.000001.png` instead. If the next frame would need more digits than `padding`, the node writes nothing and reports the error.

`on_exists` is `fail` or `unique_suffix`. Fail writes nothing when any frame is already there. Unique suffix changes the whole prefix (`plate` becomes `plate_2`) so the numbers stay aligned: `plate_2_000001.png`. There is no per-frame skip, because a gap breaks the clip.

Outputs:

- `directory` — folder to point the NLE at
- `first_frame` — first file
- `paths` — every frame, one per line, for Metadata Sidecar
- `pattern` — a note such as `project/shot/plate_%06d.png`. Resolve does not read this pattern

Workflow text inside each PNG is off by default for sequences. Use Metadata Sidecar for the shot instead.

### DaVinci Resolve

1. Keep one shot in its own folder, and do not mix PNG and TIFF in that folder.
2. Leave padding fixed. The default `plate_000001.png` is a six-digit sequence.
3. In Resolve's Media Pool, import the folder (or the first frame) with image-sequence detection on. Resolve should show one clip.
4. Set the clip frame rate yourself. PNG and TIFF do not store one.
5. These files have no colour-space tag and no LUT. They are the same 0–1 values ComfyUI was holding, clipped into 8-bit PNG or 16-bit integer TIFF. Set the clip colour space in Resolve if the grade needs it.
6. Prefer 16-bit TIFF when you still have grading to do. It is uncompressed, so a 1080p RGB frame is about 12 MB.

## Metadata sidecar

Connect `paths` from a save node to `file_path`. One path per line writes one sidecar per image, with the same prompt and seed on each row.

Leave width and height at `0` to read the size from the file. Set both if you want to override that.

`shot_0001.png` grows these neighbours:

```text
shot_0001.json
shot_0001.txt
```

JSON:

```json
{
  "generator": "comfy-utility-nodes",
  "generator_version": "0.1.0",
  "timestamp": "2026-12-07T20:15:00+00:00",
  "file": "shot_0001.png",
  "project": "project",
  "shot": "shot",
  "prompt": "prompt text",
  "negative": "",
  "seed": 7,
  "steps": 20,
  "cfg": 7.5,
  "sampler": "sampler",
  "model": "model-name",
  "width": 1280,
  "height": 720
}
```

The timestamp is local time with a numeric UTC offset, from the same clock as `{date}` and `{time}`. The text file is one field per line; line breaks inside a prompt are escaped. JSON keeps real line breaks.

Turn on **append csv** to add a row to `comfy_utility_nodes/renders.csv`. The header is written once. A file that already has a different header is left unchanged. The log is appended under a short lock so two saves do not tear a row. A cell that starts with `=`, `+`, `-`, or `@` is prefixed with `'` so a spreadsheet does not treat it as a formula.

The sidecar does not read the graph. Wire the seed, steps, cfg, sampler, and model yourself. An existing `.json` is not replaced unless you choose `unique_suffix` (`shot_0001_2.json`).

PNG saves can also embed ComfyUI's usual prompt chunk. TIFF does not. `--disable-metadata` turns that chunk off. The sidecar is separate and still writes only the fields above.

## Filename counter

The counter file lives at `comfy_utility_nodes/counters/<name>.json` under the output directory. `increment` returns the current integer and stores the next one. The first run uses `start`. Later runs ignore `start` until you choose `reset`. `read` does not write.

Connect `value` to Smart Save's counter. For a batch that uses `{counter}`, set `step` to the batch size. Otherwise the next queue repeats numbers and, with `on_exists` set to `fail`, stops instead of covering the previous files. `{batch}` does not have this overlap.

`padded` is the same integer formatted for a label, for example `0007`.

## When a file already exists

| Choice | Behaviour |
| --- | --- |
| `fail` | Write nothing for that save (a sequence is all or nothing) and report the relative path |
| `unique_suffix` | `frame.png` becomes `frame_2.png`. A sequence renames the prefix once |
| `skip` | Still images only. Leave the file, return its path, count it as not written |

There is no overwrite switch.

A failed save after the first file of a batch deletes the files that run had already created. An empty folder can remain. Bytes are written to `comfy_utility_nodes/tmp` and linked into place, so a crash is less likely to leave a half-written frame in the shot folder. A leftover `*.partial` file in that temp folder can be deleted.

## Development

Tests cover templates, padding, path safety, sidecars, and the counter. They do not need ComfyUI.

```bash
python -m pip install pytest pillow numpy
python -m pytest
```

Pillow and NumPy are only used by the image tests and by real saves. The template, sequence, sidecar, and counter tests use the standard library.

## Limitations

- Output stays inside ComfyUI's output directory. Point `--output-directory` at the disk you want.
- PNG is 8-bit. 16-bit output is uncompressed integer TIFF (RGB or RGBA), little-endian, one strip. No OpenEXR, no float, no ZIP/LZW TIFF.
- Values outside 0–1 are clipped. Non-finite pixels abort the save.
- No ICC profile, no OCIO, no ACES tag. Resolve will not see a source colour space.
- Frame rate is not stored.
- Sidecar fields are whatever you connect. The node does not look up the sampler from the graph.
- `{date}` and `{time}` are local time to the second. Two saves in the same second need `{counter}` or `{batch}` to differ.
- The Filename Counter advances once per run. A batch needs a matching `step` or `{batch}` in the name.
- Counters and the CSV log are files in the output directory. Two ComfyUI processes that share that folder share the lock.
- This pack does not encode video. It does not call ffmpeg, a cloud API, or any other network service.
- Very long templates are rejected so a Windows path stays portable. A path over about 240 characters raises before writing.

## Roadmap

- OpenEXR (half and float) and a written colour-space note
- Compressed 16-bit TIFF
- Optional encoding with an ffmpeg binary you already installed
- Filling sampler fields from the workflow when you want that
- A dry run that lists paths and writes nothing

## License

MIT. Copyright (c) 2026 Deconstruct. See [LICENSE](LICENSE).

Contributing notes are in [CONTRIBUTING.md](CONTRIBUTING.md).
