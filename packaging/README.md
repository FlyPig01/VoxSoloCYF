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
.\packaging\build-voxsolo.ps1 -Action Rollback
```

Build inputs are the existing `.venv`, `src/`, `ui/`, and the pinned RVC checkout
and assets in `.work/phase1/rvc`. The script installs or downloads nothing.
It fixes the product version to `0.1.0` unless `-ProductVersion` is supplied.
The shared protocol's `VERSION` integer is parsed without importing the app.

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
Layouts, Templates, Window, Shapes and their support modules are collected.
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

The installed directory is renamed to `dist/.rollback/` before activating the
candidate. The new GUI's `--release-check` must successfully load the UI and
handshake/enumerate the worker without opening audio. Failure restores the
previous valid program release. A later explicit rollback carries the latest
settings, recordings, and edited/imported voices back to that release. Only
generations with a valid current-format manifest qualify for automatic
rollback. The transaction journal is `dist/.voxsolo-release-state.json`.

Preservation copies data into staging before switching directories, so staging,
the live release and its retained backup need additional free disk space. A copy
failure leaves the installed directory untouched. Old backups and failed
candidates are retained for inspection, not deleted automatically.

The normal workflow produces the program directory and does not create a ZIP.
For an explicitly requested archive, add `-Archive` to the build command.
Payload sizes in the manifest exclude mutable `data/` and the manifest itself.
For that optional archive, the ZIP size and checksum are measured separately in
`build/voxsolo-release/archive-<build ID>.json`; `data/` is excluded from the ZIP.
Unsigned executables are reported as unsigned, rather than represented as
signed or guaranteed free of antivirus false positives.

New builds do not pre-create `data/recordings/`. An explicit recording save
creates it when needed. Updates and rollbacks still preserve the entire existing
`data/` directory, including any prior recordings.

`build-icon.py` renders the SVG master to the shared multi-resolution ICO.
Its optional `--preview` contact sheet is excluded from the release.

Run the filesystem-only upgrade/rollback tests with:

```powershell
.\.venv\Scripts\python.exe -B packaging\test_release_bundle.py
```
