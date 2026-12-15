import datetime
import json
import logging
import os
import threading
import time

import pyarrow as pa
import pyarrow.csv as pa_csv
import pyarrow.parquet as pq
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

# Bytes of CSV parsed at a time (roughly 30-50 thousand rows).
READ_BLOCK_SIZE = 16 * 1024 * 1024
# Rows held in memory and written together as one Parquet row group.
ROW_GROUP_SIZE = 250000
# Start a new file after this many rows.
ROWS_PER_FILE = 5000000

# The first two-year transaction period is 1975-1976.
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


def get_arrow_type(column_type):
    if isinstance(column_type, sa.Boolean):
        return pa.bool_()
    if isinstance(column_type, sa.SmallInteger):
        return pa.int16()
    if isinstance(column_type, (sa.Integer, sa.BigInteger)):
        return pa.int64()
    if isinstance(column_type, sa.Numeric):
        precision = column_type.precision or 38
        scale = column_type.scale or 0
        if precision > 38:
            return pa.decimal256(precision, scale)
        return pa.decimal128(precision, scale)
    if isinstance(column_type, sa.DateTime):
        return pa.timestamp("us")
    if isinstance(column_type, sa.Date):
        return pa.date32()
    return pa.string()


def get_arrow_schema(table_name):
    return pa.schema([pa.field(name, get_arrow_type(column.type)) for name, column in get_columns(table_name)])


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


def close_parquet_file(writer, file, row_group):
    if row_group:
        table = pa.Table.from_batches(row_group)
        writer.write_table(table, row_group_size=table.num_rows)
    writer.close()
    size = file.tell()
    file.close()
    return size


def get_transaction_period_query(table_name, transaction_period, limit=None):
    model = TABLES[table_name]["model"]
    selected = []
    for name, column in get_columns(table_name):
        arrow_type = get_arrow_type(column.type)
        if pa.types.is_date(arrow_type) or pa.types.is_timestamp(arrow_type) or pa.types.is_boolean(arrow_type):
            column = sa.cast(column, column.type)
        selected.append(column.label(name))
    query = sa.select(*selected).where(model.two_year_transaction_period == transaction_period)
    if limit:
        query = query.limit(limit)
    return query


def copy_transaction_period(query, engine, output, errors):
    try:
        with output:
            download.copy_to(query, output, engine, format="csv")
    except Exception as error:
        errors.append(error)


def read_csv(rows, schema):
    return pa_csv.open_csv(
        rows,
        read_options=pa_csv.ReadOptions(column_names=schema.names, block_size=READ_BLOCK_SIZE),
        parse_options=pa_csv.ParseOptions(newlines_in_values=True),
        convert_options=pa_csv.ConvertOptions(
            column_types=schema,
            null_values=[""],
            strings_can_be_null=True,
            quoted_strings_can_be_null=False,
            true_values=["t"],
            false_values=["f"],
        ),
    )


def write_files(rows, schema, folder):
    files = []
    if not rows.peek(1):
        return files
    file = writer = None
    row_group = []
    row_group_rows = 0
    for batch in read_csv(rows, schema):
        if batch.num_rows == 0:
            continue
        if writer is None or files[-1]["rows"] >= ROWS_PER_FILE:
            if writer is not None:
                files[-1]["bytes"] = close_parquet_file(writer, file, row_group)
                row_group = []
                row_group_rows = 0
            name = "part-{:05d}.parquet".format(len(files))
            file = open_file(join_path(folder, name), "wb")
            writer = pq.ParquetWriter(file, schema, compression="zstd")
            files.append({"name": name, "rows": 0})

        row_group.append(batch)
        row_group_rows += batch.num_rows
        files[-1]["rows"] += batch.num_rows

        if row_group_rows >= ROW_GROUP_SIZE:
            writer.write_table(pa.Table.from_batches(row_group), row_group_size=row_group_rows)
            row_group = []
            row_group_rows = 0

    if writer is not None:
        files[-1]["bytes"] = close_parquet_file(writer, file, row_group)
    return files


def write_transaction_period(connection, table_name, transaction_period, folder, limit=None):
    query = get_transaction_period_query(table_name, transaction_period, limit)
    read_end, write_end = os.pipe()
    errors = []
    copy_thread = threading.Thread(
        target=copy_transaction_period, args=(query, connection.engine, os.fdopen(write_end, "wb"), errors)
    )
    copy_thread.start()
    try:
        with os.fdopen(read_end, "rb") as rows:
            files = write_files(rows, get_arrow_schema(table_name), folder)
    finally:
        copy_thread.join()
    if errors:
        raise errors[0]
    return files


def publish_files(bucket, staging_key, live_key, names):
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
    table["columns"] = [{"name": field.name, "type": str(field.type)} for field in get_arrow_schema(table_name)]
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
