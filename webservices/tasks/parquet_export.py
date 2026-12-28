
import contextlib
import datetime
import json
import logging
import os
import shutil
import tempfile
import threading
import time

import duckdb
import s3fs
import sqlalchemy as sa
from smart_open import open as smart_open
from sqlalchemy.dialects.postgresql import TSVECTOR

from webservices import utils
from webservices.common.models import ScheduleA
from webservices.env import env
from webservices.schemas import ScheduleASchema
from webservices.tasks import download
from webservices.tasks import utils as task_utils

logger = logging.getLogger(__name__)

PARQUET_PREFIX = "bulk-downloads/data-dump/parquet"
SCHEMA_VERSION = 1

# Rows written together as one Parquet row group. DuckDB rounds this to its own
# chunk size, so row groups come out a little over or under.
ROW_GROUP_SIZE = 250000
# Start a new file after this many row groups, about 5 million rows.
ROW_GROUPS_PER_FILE = 20
# Threads DuckDB uses to parse and compress. More threads use more memory.
DUCKDB_THREADS = 4

FIRST_TRANSACTION_PERIOD = 1976

LOCK_NAME = "parquet-export"
LOCK_TIMEOUT = 6 * 60 * 60

TABLES = {
    "schedule_a": {
        "model": ScheduleA,
        "schema": ScheduleASchema,
        "exclude": {"committee_name"},
    },
}


def get_columns(table_name):
    table = TABLES[table_name]
    exclude = set(getattr(table["schema"].Meta, "exclude", ())) | table["exclude"]
    columns = []
    for attr in sa.inspect(table["model"]).column_attrs:
        column = attr.columns[0]
        if attr.key not in exclude and not isinstance(column.type, TSVECTOR):
            columns.append((attr.key, column))
    return columns


def get_column_type(column_type):
    if isinstance(column_type, sa.Boolean):
        return "BOOLEAN", "bool"
    if isinstance(column_type, sa.SmallInteger):
        return "SMALLINT", "int16"
    if isinstance(column_type, (sa.Integer, sa.BigInteger)):
        return "BIGINT", "int64"
    if isinstance(column_type, sa.Numeric):
        precision = column_type.precision or 38
        scale = column_type.scale or 0
        return "DECIMAL({},{})".format(precision, scale), "decimal128({}, {})".format(precision, scale)
    if isinstance(column_type, sa.DateTime):
        return "TIMESTAMP", "timestamp[us]"
    if isinstance(column_type, sa.Date):
        return "DATE", "date32[day]"
    # IDs, zip codes and everything else stay text
    return "VARCHAR", "string"


def get_transaction_periods():
    return list(range(FIRST_TRANSACTION_PERIOD, utils.get_current_cycle() + 1, 2))


def join_path(folder, *names):
    if folder.startswith("s3://"):
        return "/".join([folder.rstrip("/")] + list(names))
    return os.path.join(folder, *names)


def open_file(path, mode):
    if path.startswith("s3://"):
        return smart_open(path, mode, transport_params={"client": task_utils.get_s3_client()})
    if "w" in mode:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    if "b" in mode:
        return open(path, mode)
    return open(path, mode, encoding="utf-8")


def get_transaction_period_query(table_name, transaction_period, limit=None):
    model = TABLES[table_name]["model"]
    selected = []
    for name, column in get_columns(table_name):
        # cast dates and timestamps so they come out of COPY in a format DuckDB
        # reads without guessing. Numbers are left as they are: COPY writes them
        # as plain digits, and the model's sizes don't always match the database
        # (sub_id is Integer in the model but numeric(19) in the database).
        if isinstance(column.type, (sa.Date, sa.DateTime)):
            column = sa.cast(column, column.type)
        selected.append(column.label(name))
    query = sa.select(*selected).where(model.two_year_transaction_period == transaction_period)
    if limit:
        query = query.limit(limit)
    return query


def copy_into_pipe(query, engine, pipe_path, errors):
    try:
        # opening the pipe waits until the reader opens its end
        with open(pipe_path, "wb") as output:
            download.copy_to(query, output, engine, format="csv")
    except BrokenPipeError as error:
        # DuckDB stopped reading, and its own error is the one raised
        logger.warning("COPY stopped because DuckDB stopped reading the Parquet export pipe")
        errors.append(error)
    except Exception as error:
        logger.exception("COPY into the Parquet export pipe failed")
        errors.append(error)


def wait_for_copy(copy_thread, pipe_path):
    """Wait for the COPY thread to finish. If the reader stopped early, or never
    opened the pipe, open and close its end, so COPY's next open or write fails
    instead of waiting forever."""
    copy_thread.join(timeout=1)
    while copy_thread.is_alive():
        os.close(os.open(pipe_path, os.O_RDONLY | os.O_NONBLOCK))
        copy_thread.join(timeout=1)


@contextlib.contextmanager
def copy_to_pipe(query, engine):
    """Run COPY in a thread, writing its CSV into a named pipe, and yield the pipe's path.
    Raises COPY's error, if there was one, once the reader is done."""
    pipe_folder = tempfile.mkdtemp()
    pipe_path = os.path.join(pipe_folder, "rows.csv")
    os.mkfifo(pipe_path)
    errors = []
    copy_thread = threading.Thread(target=copy_into_pipe, args=(query, engine, pipe_path, errors))
    copy_thread.start()
    try:
        yield pipe_path
    finally:
        wait_for_copy(copy_thread, pipe_path)
        shutil.rmtree(pipe_folder, ignore_errors=True)
    if errors:
        raise errors[0]


def get_s3_filesystem():
    """s3fs finds the AWS credentials the same way boto3 does."""
    return s3fs.S3FileSystem(client_kwargs={"region_name": env.get_credential("AWS_DEFAULT_REGION")})


def write_files(csv_path, table_name, folder):
    """Read COPY's CSV from csv_path with DuckDB and write it into numbered Parquet files in folder.
    Returns the name, row count and size of each file."""
    columns = ", ".join(
        "'{}': '{}'".format(name, get_column_type(column.type)[0]) for name, column in get_columns(table_name)
    )
    connection = duckdb.connect()
    try:
        connection.execute("SET threads = {}".format(DUCKDB_THREADS))
        # DuckDB would otherwise download its own S3 extension; files go through s3fs instead
        connection.execute("SET autoinstall_known_extensions = false")
        connection.execute("SET autoload_known_extensions = false")
        if folder.startswith("s3://"):
            connection.register_filesystem(get_s3_filesystem())
            # Each run writes to its own new staging folder, so there is nothing to
            # replace. Without this option DuckDB lists the folder first, and s3fs
            # reports a prefix with no files in it as not found.
            overwrite = "OVERWRITE_OR_IGNORE true,"
        else:
            # DuckDB creates the folder but not its parents
            os.makedirs(os.path.dirname(folder.rstrip("/\\")), exist_ok=True)
            # remove the files of an earlier export of this transaction period
            overwrite = "OVERWRITE true,"
        # The line ending is set because DuckDB can't detect it from a pipe, and
        # memos contain \r\n. allow_quoted_nulls = false keeps empty strings ("")
        # apart from NULL (nothing). Booleans come out of COPY as t and f, which
        # DuckDB reads as they are.
        result = connection.execute("""
            COPY (
                SELECT * FROM read_csv(
                    '{csv_path}', header = false, auto_detect = false, columns = {{{columns}}},
                    delim = ',', quote = '"', escape = '"', new_line = '\\n', allow_quoted_nulls = false
                )
            ) TO '{folder}' (
                FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {row_group_size},
                ROW_GROUPS_PER_FILE {row_groups_per_file}, FILENAME_PATTERN 'part-{{i}}',
                {overwrite} RETURN_STATS true
            )
        """.format(csv_path=csv_path, columns=columns, folder=folder, row_group_size=ROW_GROUP_SIZE,
                   row_groups_per_file=ROW_GROUPS_PER_FILE, overwrite=overwrite))
        names = [description[0] for description in result.description]
        stats = [dict(zip(names, row)) for row in result.fetchall()]
    finally:
        connection.close()
    files = [
        {"name": os.path.basename(f["filename"]), "rows": f["count"], "bytes": f["file_size_bytes"]}
        for f in stats
    ]
    return sorted(files, key=lambda f: int(f["name"][len("part-"):-len(".parquet")]))


def write_transaction_period(connection, table_name, transaction_period, folder, limit=None):
    """Export one transaction period from the database into numbered Parquet files in folder."""
    query = get_transaction_period_query(table_name, transaction_period, limit)
    with copy_to_pipe(query, connection.engine) as csv_path:
        return write_files(csv_path, table_name, folder)


def publish_files(bucket, staging_key, live_key, names):
    """Copy the staged files over the live ones, then delete the live files
    the new export no longer has and the staged copies."""
    client = task_utils.get_s3_client()
    for name in names:
        client.copy({"Bucket": bucket, "Key": staging_key + "/" + name}, bucket, live_key + "/" + name)
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=live_key + "/"):
        for obj in page.get("Contents", []):
            if obj["Key"].rsplit("/", 1)[-1] not in names:
                client.delete_object(Bucket=bucket, Key=obj["Key"])
    for name in names:
        client.delete_object(Bucket=bucket, Key=staging_key + "/" + name)


def update_manifest(root, table_name, transaction_period, files):
    """Record one transaction period's files in manifest.json, keeping the other transaction periods."""
    path = join_path(root, "manifest.json")
    try:
        with open_file(path, "r") as manifest_file:
            manifest = json.load(manifest_file)
    except (OSError, ValueError):
        manifest = {}

    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    manifest["schema_version"] = SCHEMA_VERSION
    manifest["generated_at"] = now
    table = manifest.setdefault("tables", {}).setdefault(table_name, {})
    table["columns"] = [
        {"name": name, "type": get_column_type(column.type)[1]} for name, column in get_columns(table_name)
    ]
    table.setdefault("transaction_periods", {})[str(transaction_period)] = {
        "rows": sum(f["rows"] for f in files),
        "exported_at": now,
        "files": [
            {
                "path": "{}/two_year_transaction_period_{}/{}".format(table_name, transaction_period, f["name"]),
                "rows": f["rows"],
                "bytes": f["bytes"],
            }
            for f in files
        ],
    }
    with open_file(path, "w") as manifest_file:
        json.dump(manifest, manifest_file, indent=2)


def export_transaction_period(connection, table_name, transaction_period, output_dir=None, limit=None):
    """Export one transaction period and record it in the manifest.

    Without output_dir, the files are written to a staging folder in the public
    bucket and only copied into place once they are all written, so people never
    download a half-written transaction period. With output_dir, they are written
    straight to that local folder.
    """
    start = time.time()
    folder = "two_year_transaction_period_{}".format(transaction_period)
    if output_dir:
        root = output_dir
        target = join_path(root, table_name, folder)
    else:
        bucket = env.get_credential("AWS_PUBLIC_BUCKET")
        root = "s3://{}/{}".format(bucket, PARQUET_PREFIX)
        run_id = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        live_key = "{}/{}/{}".format(PARQUET_PREFIX, table_name, folder)
        staging_key = "{}/_staging/{}/{}/{}".format(PARQUET_PREFIX, run_id, table_name, folder)
        target = "s3://{}/{}".format(bucket, staging_key)
    files = write_transaction_period(connection, table_name, transaction_period, target, limit)
    if not output_dir:
        publish_files(bucket, staging_key, live_key, [f["name"] for f in files])

    update_manifest(root, table_name, transaction_period, files)
    return {
        "transaction_period": transaction_period,
        "rows": sum(f["rows"] for f in files),
        "files": len(files),
        "mb": round(sum(f["bytes"] for f in files) / 1024 / 1024, 1),
        "seconds": round(time.time() - start),
    }
