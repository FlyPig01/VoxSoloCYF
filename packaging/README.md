# VoxSoloCYF release packaging

Use `build-voxsolo.ps1` for the product release. The GPU diagnostic build uses
`build-rvc-smoke.ps1` and has its own manifest and verification commands.
Its output lives at `.work/phase1/frozen/rvc-smoke/`, outside the product's
`dist/` directory. The diagnostic builder includes `src/` for the shared engine.

```powershell
# Build both programs, stage all offline assets, verify every managed file.
.\packaging\build-voxsolo.ps1

# Publish the normal directory build; no ZIP is created.
.\packaging\build-voxsolo.ps1 -Publish

# Optionally scan the candidate with Windows Defender before publication.
.\packaging\build-voxsolo.ps1 -ScanDefender -Publish

# Validate a candidate or the installed release without building.
.\packaging\build-voxsolo.ps1 -Action Validate -Candidate 'D:\release\VoxSoloCYF'

# Activate an already validated candidate; the app and worker must be closed.
.\packaging\build-voxsolo.ps1 -Action Publish -Candidate '<printed staging path>'
.\packaging\build-voxsolo.ps1 -Action Update -Candidate 'D:\release\VoxSoloCYF'
```

Build inputs are the existing `.venv`, `src/`, `ui/`, and the pinned RVC checkout
and assets in `.work/phase1/rvc`. The script installs or downloads nothing.
It fixes the product version to `0.1.0` unless `-ProductVersion` is supplied.
The shared protocol's `VERSION` integer is parsed without importing the app.

For local Mandarin recognition during calibration, install the backend dependencies
from `locks/calibration-win-x64-py312.txt`. Pass `-CalibrationAssets` the directory
that contains `model.int8.onnx` and `tokens.txt`. The build stages those two files
under `models/calibration/paraformer` and packages the recognition runtime with
the worker. [Paraformer model files](https://k2-fsa.github.io/sherpa/onnx/pretrained_models/offline-paraformer/paraformer-models.html)

Before either analysis begins, the source, external UI, specs and custom hooks
are copied to `build/voxsolo-release/snapshot`. Both programs and the final UI
directory come from that same verified snapshot. Source hashes before and after
capture must agree; a build lock prevents a concurrent release build from
overwriting the snapshot. Changes made to working sources after capture affect
only the next build. The manifest records the snapshot's files and checksum.

Both specs use their own PyInstaller work/staging paths and disable UPX. One
build ID is written to `ui-runtime/build-info.json` and
`worker/runtime/build-info.json`. The root `manifest.json` contains the matching
component identities and executable hashes, a full managed-file inventory,
asset checksums, source revision, exact payload sizes, signature status, and
Defender scan status. A scan that did not run is recorded as `not_run`.

After file verification, the staged GUI must pass `--release-check`, including
the actual frozen worker import, handshake and device enumeration. No audio
stream opens. Failure stops the build before any ZIP is written or publication
is attempted. The archive helper also independently requires a matching passed
release check in the manifest.

The frontend uses a project hook for QtQml: only QtQml, QtQuick, Basic Controls,
Layouts, Templates, Window, Shapes, Dialogs and their support modules are collected.
The stock hook collects all installed QML modules, which can pull in unrelated
WebEngine and 3D libraries. Revisit this explicit import closure whenever the
UI adds another Qt module or switches its control style.

The complete candidate is under `dist/.staging/<build ID>/VoxSoloCYF`, and the
installed directory is `dist/VoxSoloCYF`. Activation requires staging on the
same volume, checks that the existing executables are stopped, and preserves
the existing `data/` tree. If any file in a managed voice directory was changed,
added, or removed, that entire voice directory is preserved, including an edited
default voice. Additional imported voice folders are also preserved. The root
manifest records these as user models; it does not overwrite the user's model
and index with a mixed pair from different releases.

Before activation, the candidate must pass `--release-check`, loading the UI
and handshaking/enumerating the worker without opening audio. Publication keeps
the current `data/` directory and edited/imported voices, then permanently
deletes the previous program files before moving the candidate into place. No
program backup or rollback release is created. If the post-install probe fails,
the new program remains installed and must be repaired or rebuilt.

Preservation copies data into staging before switching directories, so the
candidate and current release temporarily coexist during the update. A copy
failure leaves the installed directory untouched. PyInstaller component output
is deleted after copying into the candidate, and failed build staging is removed.

The normal workflow produces the program directory and does not create a ZIP.
For an explicitly requested archive, add `-Archive` to the build command.
Payload sizes in the manifest exclude mutable `data/` and the manifest itself.
For that optional archive, the ZIP size and checksum are measured separately in
`build/voxsolo-release/archive-<build ID>.json`; `data/` is excluded from the ZIP.
Unsigned executables are reported as unsigned, rather than represented as
signed or guaranteed free of antivirus false positives.

Use `build-installer.ps1 -Bundle <verified staging path>` with Inno Setup 6.5 or
later to produce the per-user installer in `dist/Installer`. Run this before
activating the candidate so the installer packages the bundled voices only.
The installer EXE and adjacent `.bin` file belong together. Inno installations
without the Simplified Chinese translation can pass the official `.isl` file
with `-LanguageFile`. The uninstaller sends the same-user shutdown request to
the installed instance and checks the current Windows recording defaults. If
VB-CABLE is a default input, the interactive uninstaller offers to open Windows
recording settings or continue. Silent uninstall records the result in its log.
Imported voices and settings stay in the installation folder, and the VB-CABLE
driver is managed independently. [Inno Setup translations](https://jrsoftware.org/inno-setup/translations)

The current product does not create audition recordings. Updates carry the
existing `data/` directory forward, including recordings saved by older versions.

`build-icon.py` renders the SVG master to the shared multi-resolution ICO.
Its optional `--preview` contact sheet is excluded from the release.

Run the filesystem-only release update tests with:

```powershell
.\.venv\Scripts\python.exe -B packaging\test_release_bundle.py
```
