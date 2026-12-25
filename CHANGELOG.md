# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.1.1] - 2026-12-26

### Fixed

- The filesystem backend no longer serves incomplete packages. A download during an
  upload returned the part received so far, and a server that was killed during an
  upload kept serving that part and rejected uploading the package again

## [2.1.0] - 2026-12-26

### Added

- **Build tags** - An optional first path segment scopes the vcpkg protocol to a
  build stream: `/{tag}/{name}/{version}/{sha}/{triplet}`. Tags are isolated from
  each other and from the untagged namespace, and need no vcpkg client change
  because the tag is part of the configured base URL
- **Content deduplication with reference counting** - A package is stored once
  per identity (`name/version/sha/triplet`); tags reference it. Uploading a
  package another tag already holds stores no new bytes, and deleting it from one
  tag keeps the others working until the last reference is gone
- **Per-tag retention limits** - `VCPKG_TAGS_MAX_PACKAGES_PER_TAG` and
  `VCPKG_TAGS_MAX_BYTES_PER_TAG` evict a tag's oldest entries
- **Tag validation** - `VCPKG_TAGS_PATTERN` and `VCPKG_TAGS_ALLOWED` reject
  unknown tag names with `400` instead of silently creating a namespace
- **Storage backend metadata API** - `put_metadata`, `get_metadata`,
  `delete_metadata` and `list_metadata` let the tag index work identically on
  every backend; package operations take an optional `scope` prefix
- **Package list sorting** - Sort by name, builds, size or last upload. The list
  shows the number of results and pages, pages through search results too, and
  has new columns for builds and the last upload
- **Copy button for ABI hashes** on the package page, which only showed the first
  twelve characters

### Performance

- HEAD and GET requests no longer hash the whole package on the filesystem
  backend, which made every check as slow as reading the file
- HEAD and GET requests resolve a package once instead of twice, which saves at
  least one round trip per request on the object stores
- Uploads to S3, MinIO, Azure and Google Cloud Storage stream in parts instead of
  holding the package in memory two to three times. Google Cloud Storage
  downloads stream as well
- S3 listings, filesystem listings and Azure downloads no longer block all other
  requests while they run
- Dashboard pages share one storage listing instead of making two each
- Uploads into a tag with retention limits no longer re-read every entry of the tag

### Fixed

- `docker-compose.simple.yml` and the README example set four workers, which the
  server rejects while build tags are enabled
- "Recent uploads" showed the first packages by name instead of the newest ones
- Search ignored every package after the first 1000
- "Latest version" compared versions as text, so 1.9 ranked above 1.10
- The package page counted at most 50 builds in its totals
- Downloads from a write-only server return 404 instead of 200 without a body
- Filesystem timestamps carry a time zone, so the dashboard shows the right time
  when server and browser are in different ones

### Changed

- **Filesystem ETags** are derived from modification time and size instead of the
  MD5 of the content. ETags are opaque; use the ABI hash to identify a package
- MinIO containers use a maintained, digest-pinned Chainguard image after public
  Quay pulls became unavailable; existing volumes require write access for UID 65532

- **Dashboard redesign** - A hit-rate gauge leads the dashboard and statistics
  pages, followed by a strip of key figures. Light and dark themes follow the
  system setting and can be switched from the header; tables keep the package
  column in view on phones; failed refreshes keep the last figures and show a
  notice. Atkinson Hyperlegible Next and Mono are bundled and served locally
- **Dependencies** - Python dependencies raised to their current releases
  (FastAPI 0.168, Starlette 1.11, uvicorn 0.58, Pydantic 2.14, structlog 26,
  pytest 9, mypy 2.5, ruff 0.17), HTMX 2.0 to 4.0, and the documentation site to
  Astro 7.5, Starlight 0.43 and Mermaid 12.4. The test suite uses httpx2, which
  replaces httpx in Starlette's test client
- Package uploads report `tag`, `namespace`, `deduplicated` and `evicted`
- `list_packages` now uses a shared key parser on every backend, so harbor's own
  bookkeeping documents are never reported as packages

### Compatibility

- The untagged routes and their storage layout are unchanged, so existing caches
  keep working with no migration. Packages written before this release stay
  readable through the untagged routes and are adopted into the default namespace
  the first time they are tagged. `VCPKG_TAGS_ENABLED=false` restores the exact
  previous behaviour

## [2.0.0] - 2025-01-19

### Added

- **Plugin-based storage architecture** - Storage backends are now plugins discovered via entry points
- **Multiple storage backends**:
  - Filesystem (default) - Local file storage
  - MinIO - S3-compatible object storage
  - AWS S3 - Native S3 support
  - Azure Blob Storage - Azure cloud storage
  - Google Cloud Storage - GCP cloud storage
- **Web dashboard** - Monitor cache statistics and browse packages
  - Real-time statistics with HTMX
  - Package browser with search
  - Storage backend indicator
- **Authentication system**:
  - Token-based authentication
  - HTTP Basic authentication
  - Configurable read/write permissions
- **Prometheus metrics** - Built-in `/metrics` endpoint for monitoring
- **Health check endpoints**:
  - `/health` - Basic health check
  - `/health/ready` - Readiness probe
  - `/health/live` - Liveness probe
  - `/health/details` - Detailed health information
- **Structured logging** - Using structlog for JSON-formatted logs
- **Development scripts**:
  - `setup-dev.sh` - Set up development environment
  - `dev-server.sh` - Start development server with hot reload
  - `test.sh` - Run test suite
  - `lint.sh` - Run linter
  - `docs.sh` - Build and serve documentation
- **MkDocs documentation** - Comprehensive documentation site
- **GitHub Actions**:
  - CI workflow for testing and linting
  - Docker image build and push
  - Release workflow

### Changed

- **Rewritten from scratch** - Complete rewrite from single-file to modular architecture
- **Default storage** - Changed from MinIO to filesystem for easier getting started
- **Configuration** - Now uses nested Pydantic Settings with `__` delimiter
- **Package structure** - Proper Python package under `src/vcpkg_harbor/`

### Removed

- Single-file `main.py` architecture (replaced with modular structure)

## [1.0.0] - 2024-XX-XX

### Added

- Initial release
- MinIO storage backend
- Basic REST API for vcpkg binary caching
- Docker support

[2.1.1]: https://github.com/rennerdo30/vcpkg-harbor/compare/v2.1.0...v2.1.1
[2.1.0]: https://github.com/rennerdo30/vcpkg-harbor/releases/tag/v2.1.0
[2.0.0]: https://github.com/rennerdo30/vcpkg-harbor/compare/v1.0.0...v2.0.0
[1.0.0]: https://github.com/rennerdo30/vcpkg-harbor/releases/tag/v1.0.0
