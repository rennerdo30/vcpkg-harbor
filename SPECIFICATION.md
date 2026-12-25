# Cache consistency requirements

- Package identities cannot address the internal `_harbor` storage namespace.
- Cache writes require authentication when authentication is enabled, including
  paths beginning with dashboard names.
- Cross-tag deduplication requires matching SHA-256 content digests. Conflicting
  bytes return HTTP 409 without creating a tag reference.
- Missing objects can be re-uploaded and stale references can be deleted.
- A package becomes visible only after its upload is complete. Interrupted uploads
  and server crashes leave no partial package. The filesystem backend receives
  uploads in `_harbor/uploads` and renames them into place.
- Tag mutations, including retention and object deletion, run serially in one
  writer process. Tagged deployments support one worker and one replica.
- Tag validation errors return HTTP 400 before storage operations.

# Performance requirements

- HEAD requests must not read package content. ETags come from storage metadata;
  the filesystem backend derives them from modification time and size.
- A HEAD or GET request resolves the package once: one index lookup and one
  metadata lookup, plus the transfer for GET.
- Blocking storage calls, including listings and downloads, run in worker
  threads and never on the event loop.
- Object store uploads and downloads stream in parts. Memory use must not grow
  with the package size.
- Dashboard pages and health details share one storage listing. It is reused for
  up to 15 seconds and discarded as soon as this process stores or deletes a
  package.
- Retention keeps the entries of a tag in memory after the first use. This relies
  on the single writer process that build tags require.

# Dashboard requirements

- "Recent uploads" and package search cover the whole cache.
- Package lists show the number of results, can be sorted by name, builds, size
  and last upload, and keep search and order while paging.
- Versions are ordered by numeric value, so 1.10 is newer than 1.9.

# Proxy routing requirements

- `VCPKG_PROXY_ROOT_PATH` is applied by the application's outermost middleware,
  which sets the ASGI `root_path`. The CLI must not also
  pass it as uvicorn's `root_path` argument.
- Both prefix-preserving and prefix-stripping proxies must serve dashboard
  pages, bundled assets, and cache HEAD/GET/PUT/DELETE requests.
- Regression coverage must launch the real CLI so server path transformations
  are included in routing tests.

# Container integration requirements

- MinIO integration tests and Compose examples use an anonymously pullable,
  digest-pinned maintained image with the existing S3 API and credential settings.
- Compose health checks use tools included in that image. Existing MinIO volumes
  require owner-managed write access for the image's UID/GID 65532.
