"""Pre-flight checks before ingest: database, storage, EDGAR reachability and the embedding model.

The contract for every check in this module is simple: a check never
raises. Each one returns a CheckResult, and a failure, whether it happens
while talking to the service or while setting up the client for it, comes
back as a CheckResult with ok set to False and the reason in the detail.
run_checks can therefore always report the full picture in one pass, and
the exit code in main is the only place a failure stops the run.
"""

import argparse
import logging
from dataclasses import dataclass

from app.config import get_settings
from app.db import count_chunks
from app.ingest.embed import embed_texts

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str


def run_checks(skip_embeddings: bool = False, skip_s3: bool = False, skip_edgar: bool = False) -> list[CheckResult]:
    """Run every enabled check and return one CheckResult per check.

    The database check always runs. Embeddings and EDGAR can be skipped,
    and the storage check follows the configured provider: S3 gets its own
    check, anything else uses the local storage check.
    """
    results = [_check_database()]
    if not skip_embeddings:
        results.append(_check_embedding_provider())
    provider = get_settings().resolved_storage_provider
    if provider == "s3":
        if not skip_s3:
            results.append(_check_s3())
    else:
        results.append(_check_storage())
    if not skip_edgar:
        results.append(_check_edgar())
    return results


def _check_storage() -> CheckResult:
    """Check that the configured local storage location is usable."""
    name = f"storage:{get_settings().resolved_storage_provider}"
    try:
        from app.ingest.storage import check_storage

        ok, detail = check_storage()
        return CheckResult(name, ok, detail)
    except Exception as exc:
        return CheckResult(name, False, f"{type(exc).__name__}: {exc}")


def _check_edgar() -> CheckResult:
    """Check that EDGAR answers, so ingest can rely on reaching it."""
    try:
        from app.ingest.edgar import check_edgar_reachable

        ok, detail = check_edgar_reachable()
        return CheckResult("edgar", ok, detail)
    except Exception as exc:
        return CheckResult("edgar", False, f"{type(exc).__name__}: {exc}")


def _check_database() -> CheckResult:
    """Check the database answers and report how many chunks it holds."""
    try:
        chunks = count_chunks()
        return CheckResult("database", True, f"connected; chunks={chunks}")
    except Exception as exc:
        return CheckResult("database", False, f"{type(exc).__name__}: {exc}")


def _check_embedding_provider() -> CheckResult:
    """Check the embedding provider returns a vector of the expected size."""
    try:
        settings = get_settings()
        vector = embed_texts(["preflight"])[0]
        if len(vector) != settings.embedding_dimensions:
            return CheckResult(
                "embeddings",
                False,
                f"expected {settings.embedding_dimensions} dims, got {len(vector)}",
            )
        return CheckResult("embeddings", True, f"{settings.embedding_provider}:{settings.embedding_model}")
    except Exception as exc:
        return CheckResult("embeddings", False, f"{type(exc).__name__}: {exc}")


def _check_s3() -> CheckResult:
    """Check the configured S3 bucket exists and can be reached.

    A disabled S3 or an empty bucket name is answered from settings alone,
    before any client is built. The disabled shortcut only applies when
    the resolved storage provider is not S3: an explicit
    STORAGE_PROVIDER=s3 wins over the S3_ENABLED switch in settings, so
    that configuration must still face the bucket check. Import failures
    are reported like any other failed check, never raised.
    """
    settings = get_settings()
    if not settings.s3_enabled and settings.resolved_storage_provider != "s3":
        return CheckResult("s3", True, "disabled by S3_ENABLED=false")
    if not settings.s3_bucket.strip():
        return CheckResult("s3", False, "S3_BUCKET is required when the storage provider is s3")

    try:
        from botocore.exceptions import ClientError

        import boto3
    except Exception as exc:
        return CheckResult("s3", False, f"{type(exc).__name__}: {exc}")

    try:
        client = boto3.client("s3", region_name=settings.aws_region)
        client.head_bucket(Bucket=settings.s3_bucket)
        return CheckResult("s3", True, f"bucket exists: {settings.s3_bucket}")
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", type(exc).__name__)
        return CheckResult("s3", False, f"{code}: unable to access bucket {settings.s3_bucket}")
    except Exception as exc:
        return CheckResult("s3", False, f"{type(exc).__name__}: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-embeddings", action="store_true")
    parser.add_argument("--skip-openai", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--skip-s3", action="store_true")
    parser.add_argument("--skip-edgar", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

    results = run_checks(
        skip_embeddings=args.skip_embeddings or args.skip_openai,
        skip_s3=args.skip_s3,
        skip_edgar=args.skip_edgar,
    )
    for result in results:
        status = "ok" if result.ok else "fail"
        print(f"{status:4} {result.name}: {result.detail}")
    if not all(result.ok for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
