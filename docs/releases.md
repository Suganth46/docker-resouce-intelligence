# Versioned releases

Maintainers publish a tested commit by pushing a tag such as `v1.2.3`.
Only final semantic versions are accepted. The workflow builds both images,
checks dependencies and images for critical vulnerabilities, and promotes
the verified image archives to GHCR. The GitHub release includes generated
change notes and separate SPDX JSON software bills of materials.

To deploy a published version, use Docker Compose 2.24.4 or newer. Follow
the normal deployment environment setup first, then from deployment run

```sh
export DRI_VERSION=v1.2.3  # replace with a published version
docker compose -f docker-compose.yml -f compose.release.yml up -d --no-build
```

For private packages, authenticate Docker to ghcr.io with package read
access. To roll back, check schema compatibility before selecting an earlier tag.
