# Worker images

The image definitions are for `linux/amd64` only. Both run the JSONL worker as UID/GID
10001, install the project from the checked-in `uv.lock`, include `ffmpeg`/`ffprobe`,
and use a fixed OS package snapshot. The final image omits `pip` and `uv`, and the root
filesystem is not configured for runtime package installation. The image creates
writable `/work`, `/models`, and `/cache` directories for runtime mounts.

- `Dockerfile.cpu` pins the official Python 3.13 slim Bookworm amd64 manifest to
  `sha256:2250ab58be81eeb3fc8bf1aed26c0cf3f3067a82646d2d769e032613e7432d7f` and Debian
  packages to snapshot `20261220T000000Z`.
- `Dockerfile.cuda` pins the NVIDIA CUDA 13.5.1 runtime Ubuntu 24.04 amd64 manifest to
  `sha256:f1365bee820a89cc5e52a21260cbbd5d3e5eafdee3d421f9877c3a3e0d886a71` and pins
  Ubuntu packages to snapshot `20261220T000000Z`.

Base image references were checked against the Docker Hub image details for
[Python](https://hub.docker.com/layers/library/python/3.13-slim-bookworm/images/sha256-2250ab58be81eeb3fc8bf1aed26c0cf3f3067a82646d2d769e032613e7432d7f)
and
[NVIDIA CUDA](https://hub.docker.com/layers/nvidia/cuda/13.5.1-runtime-ubuntu24.04/images/sha256-f1365bee820a89cc5e52a21260cbbd5d3e5eafdee3d421f9877c3a3e0d886a71).

The CPU image contains TTSForge's provider-neutral base, and the CUDA image adds NVIDIA
CUDA runtime libraries. Neither image installs a speech engine or model, or certifies a
GPU, driver combination, conversion or throughput. Image builds and the JSONL smoke test
do not establish hardware support. Model provisioning remains gated by the application
runtime policy.

`.github/workflows/container-images.yml` builds both variants, requests BuildKit SBOM
and provenance attestations, scans for fixed HIGH/CRITICAL vulnerabilities with Trivy,
and runs an unprivileged worker handshake smoke test. It retains build metadata and scan
output for 14 days. It does not publish or sign an image. Any later release must record
the pushed immutable image digest and retain and verify its SBOM/provenance and real
runtime test evidence before claiming support.
