# Security Policy

## Supported versions

Security fixes are made on the default branch (`main`) and included in the next
tagged release. Older releases are not patched.

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability. Use GitHub's private
security advisory workflow for the repository and include reproduction steps,
affected inputs, and the expected impact.

## Trust model

Recordings, uploaded files and downloaded archives are treated as untrusted input.

- **Archive extraction** rejects links, special files, absolute paths and
  parent-path traversal, and publishes extracted files atomically.
- **Recording analysis** reads bag metadata and message timing for every topic.
  For supported message types (odometry, IMU, velocity commands, transforms,
  diagnostics, images, laser scans and point clouds), payloads are deserialized
  with [`rosbags`](https://gitlab.com/ternaris/rosbags). Deserialization failures
  are counted and reported; timing analysis still completes.
- **Uploads** to the local API are limited by `DATASET_UPLOAD_MAX_BYTES`
  (default 256 MiB) and stored in a dedicated Docker volume.

The Docker Compose stack is a local development demo. Its API, web UI and Flink
dashboard have no authentication and publish ports on the host. Do not expose them
to an untrusted network.

## Hosted read-only demo mode

For public hosting, enable `WORKBENCH_PUBLIC_DEMO=1` (or `ros-telemetry serve --public-demo`)
and build the single-container image from `Dockerfile.hosted`:

- **Read-only enforcement**: Forces offline mode, rejects `POST /api/datasets/upload`
  and `POST /api/investigations/{dataset_id}/preparation` with HTTP `403`, and excludes
  local filesystem roots and user uploads from the dataset catalog.
- **Frozen bundle verification**: Pre-built `data/investigations/` bundles load without
  shipping raw bag files while still enforcing analysis identity, path containment,
  `recipe_signature`, and SHA-256 verification of every incident artifact.
- **Container & HTTP hardening**: `Dockerfile.hosted` runs as the non-root `workbench`
  user (UID `10001`), disables cross-origin CORS by default when `WEB_ORIGIN` is unset,
  and attaches `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`,
  `Permissions-Policy`, and `Content-Security-Policy` headers on every response.
- **Analytics**. Only the public demo at `https://ros.mikeyh.com` loads the Google
  tag for the personal site's GA4 stream. The initial page location excludes query
  strings and fragments. Local instances and other hosts keep the default policy.
