# VoxSoloCYF release packaging

Run a staged build from the repository:

~~~powershell
.\packaging\build-voxsolo.ps1
~~~

The build uses the existing Python 3.12 virtual environment. The worker stages Seed-VC v1 Base for GPU file conversion, Seed-VC v1 Tiny for GPU real-time conversion, and MeanVC 2 for both CPU routes. Base and Tiny share the CAMPPlus checkpoint in `models/base/seed-vc-v1-tiny/`. The two MeanVC 2 routes share the 120＋40 ms conversion model and Vocos, with 160 ms and 80 ms content encoders for file and real-time conversion respectively. The worker carries one CUDA-enabled PyTorch runtime and two AISHELL-3 references with their MeanVC 2 speaker embeddings.

`locks/voice-models.json` pins the asset paths, SHA-256 hashes and upstream revisions. A rebuild can source model files and licenses from the current `dist/VoxSoloCYF` if their development inputs are absent. Each reused model must match the lock. The build can also reuse the shipped Seed-VC and MeanVC 2 source trees when their development checkouts are absent.

Both executables and the QML tree come from one source snapshot. Publisher reports include executable identities, model hashes and actual sizes. PyInstaller outputs move into the candidate on the same volume; the candidate lives under dist/.staging/<build-id>/VoxSoloCYF.

Verify a candidate or test it from a Chinese path:

~~~powershell
.\packaging\build-voxsolo.ps1 -Action Validate -Candidate '<printed staging path>'
.venv\Scripts\voxsolo-python.exe -B packaging\check-portable-release.py --source '<printed staging path>'
~~~

The build runs offline startup, worker handshake and device enumeration. Check both file routes and both real-time routes on the candidate. The relocation check uses hard links for unchanged runtime and model files where supported.

Publish to dist/VoxSoloCYF after closing both executables:

~~~powershell
.\packaging\build-voxsolo.ps1 -Action Publish -Candidate '<printed staging path>'
~~~

The publisher migrates data/, including settings and imported voice materials. Modified or imported RVC voice folders move to data/legacy-rvc-voices. The active models/voices contains the new built-in references and speaker embeddings. Publishing replaces the previous program files and retains one current program directory.

The installer builder accepts a verified candidate before publication. Use build-installer.ps1 -Bundle '<printed staging path>' when an installer is needed. The legacy benchmark script build-rvc-smoke.ps1 is for historical test artifacts under .work, outside the product build.

Run the release transaction tests with:

~~~powershell
.venv\Scripts\voxsolo-python.exe -B packaging\test_release_bundle.py
~~~
