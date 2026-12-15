#!/usr/bin/env python
import os
import subprocess
import networkx as nx
import sqlalchemy as sa
import datetime
import requests
from webservices import flow
from webservices.env import env
from webservices.common.models import db
from webservices.config import check_config
from webservices.utils import post_to_slack
from cli import logger
from webservices.tasks import parquet_export
from webservices.tasks.utils import get_redis_instance
from redis.exceptions import LockError


def refresh_materialized(concurrent=True):
    """Refresh materialized views in dependency order
       We usually want to refresh them concurrently so that we don't block other
       connections that use the DB. In the case of tests, we cannot refresh concurrently as the
       tables are not initially populated.
    """
    logger.info("Refreshing materialized views...")

    materialized_view_names = {
        "audit_case": [
            "ofec_audit_case_mv",
            "ofec_audit_case_category_rel_mv",
            "ofec_audit_case_sub_category_rel_mv",
            "ofec_committee_fulltext_audit_mv",
            "ofec_candidate_fulltext_audit_mv",
        ],
        "cand_cmte_linkage": ["ofec_cand_cmte_linkage_mv"],
        "candidate_aggregates": ["ofec_candidate_totals_mv"],
        "candidate_detail": ["ofec_candidate_detail_mv"],
        "candidate_election": ["ofec_candidate_election_mv"],
        "candidate_flags": ["ofec_candidate_flag_mv"],
        "candidate_fulltext": ["ofec_candidate_fulltext_mv"],
        "candidate_history": ["ofec_candidate_history_mv"],
        "candidate_history_future": ["ofec_candidate_history_with_future_election_mv"],
        "candidate_totals_detail": ["ofec_candidate_totals_detail_mv"],
        "committee_detail": ["ofec_committee_detail_mv"],
        "committee_fulltext": ["ofec_committee_fulltext_mv"],
        "committee_history": ["ofec_committee_history_mv"],
        "communication_cost": ["ofec_communication_cost_mv"],
        "communication_cost_by_candidate": [
            "ofec_communication_cost_aggregate_candidate_mv"
        ],
        "electioneering": ["ofec_electioneering_mv"],
        "electioneering_by_candidate": ["ofec_electioneering_aggregate_candidate_mv"],
        "elections_list": ["ofec_elections_list_mv"],
        "filing_amendments_house_senate": [
            "ofec_house_senate_electronic_amendments_mv",
            "ofec_house_senate_paper_amendments_mv",
        ],
        "filing_amendments_pac_party": [
            "ofec_pac_party_electronic_amendments_mv",
            "ofec_pac_party_paper_amendments_mv",
        ],
        "filing_amendments_presidential": [
            "ofec_presidential_electronic_amendments_mv",
            "ofec_presidential_paper_amendments_mv",
        ],
        "filings": [
            "ofec_filings_amendments_all_mv",
            "ofec_filings_all_mv",
        ],
        "ofec_agg_coverage_date": ["ofec_agg_coverage_date_mv"],
        "ofec_pcc_to_pac": ["ofec_pcc_to_pac_mv"],
        "ofec_sched_a_agg_state": ["ofec_sched_a_agg_state_mv"],
        "ofec_sched_e_mv": ["ofec_sched_e_mv"],
        "ofec_form_56_mv": ["ofec_form_56_mv"],
        "ofec_sched_a_aggregate_employer": ["ofec_sched_a_aggregate_employer_mv"],
        "ofec_sched_a_aggregate_occupation": ["ofec_sched_a_aggregate_occupation_mv"],
        "reports_house_senate": ["ofec_reports_house_senate_mv"],
        "reports_ie": ["ofec_reports_ie_only_mv"],
        "reports_pac_party": ["ofec_reports_pac_party_mv"],
        "reports_presidential": ["ofec_reports_presidential_mv"],
        "sched_a_by_size_merged": ["ofec_sched_a_aggregate_size_merged_mv"],
        "sched_a_by_state_recipient_totals": [
            "ofec_sched_a_aggregate_state_recipient_totals_mv"
        ],
        "sched_e_by_candidate": ["ofec_sched_e_aggregate_candidate_mv"],
        "schedule_a_national_party": ["ofec_sched_a_national_party_mv"],
        "schedule_b_national_party": ["ofec_sched_b_national_party_mv"],
        "sched_b_by_recipient": ["ofec_sched_b_aggregate_recipient_mv"],
        "sched_h4": ["ofec_sched_h4_mv"],
        "schedule_d": ["ofec_sched_d_mv"],
        "totals_combined": ["ofec_totals_combined_mv"],
        "totals_house_senate": ["ofec_totals_house_senate_mv"],
        "totals_ie": ["ofec_totals_ie_only_mv"],
        "totals_presidential": ["ofec_totals_presidential_mv"],
        "totals_inaugural_donations": ["ofec_totals_inaugural_donations_mv"],
        "totals_national_party": ["ofec_totals_national_party_mv"],
        "ofec_ie_so_aggregate": ["ofec_ie_so_aggregate_mv"]
    }

    graph = flow.get_graph()

    with db.engine.begin() as connection:
        for node in nx.topological_sort(graph):
            materialized_views = materialized_view_names.get(node, None)

            if materialized_views:
                for mv in materialized_views:
                    logger.info("Refreshing %s", mv)

                    if concurrent:
                        refresh_command = "REFRESH MATERIALIZED VIEW CONCURRENTLY {}".format(
                            mv
                        )
                    else:
                        refresh_command = "REFRESH MATERIALIZED VIEW {}".format(mv)

                    connection.execute(
                        sa.text(refresh_command)
                    )
            else:
                logger.error("Error refreshing node {}: not found.".format(node))

    logger.info("Finished refreshing materialized views.")


def create_public_api_key(
        space,
        first_rate_limit,
        first_rate_limit_duration,
        second_rate_limit,
        second_rate_limit_duration):

    logger.info("Creating new public API key for {} environment".format(space))
    UMBRELLA_ADMIN_AUTH_TOKEN = env.get_credential("UMBRELLA_ADMIN_AUTH_TOKEN")
    API_KEY = env.get_credential("FEC_WEB_API_KEY_PUBLIC")

    header = {
        "X-Admin-Auth-Token": UMBRELLA_ADMIN_AUTH_TOKEN,
        "X-Api-Key": API_KEY,
        "Content-Type": "application/json; charset=UTF-8",
    }

    create_api_key_params = {
        "first_name": space,
        "last_name": "Public API Key",
        "email": env.get_credential("FEC_EMAIL"),
        "use_description": "FEC_WEB_API_KEY_PUBLIC for {} environment. Rate limited key per IP. Created {}".format(
            space,
            datetime.datetime.today()),
        "registration_source": "update_public_api_key task",
        "throttle_by_ip": True,
        "terms_and_conditions": True,
        "created_at": datetime.datetime.now().isoformat(),
        "creator": {
            "username": "auto-generated"
        },
        "settings": {
            "allowed_referers": ["*",],
            "rate_limit_mode": "custom",
            "rate_limits": [{
                "limit_by": "apiKey",
                "response_headers": True,
                "limit": first_rate_limit,
                "duration": first_rate_limit_duration
                },
                {
                "limit_by": "apiKey",
                "response_headers": False,
                "limit": second_rate_limit,
                "duration": second_rate_limit_duration,
                }
            ],

        }
    }

    url = "https://api.data.gov/api-umbrella/v1/users.json"

    response = requests.post(url, json=create_api_key_params, headers=header)

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as error:
        error_message = """Error occured when creating API key during
            the execution of the environment variable modification script."""
        logger.error(error_message)
        logger.error("Error occured with creating API key: {}".format(error))
        raise

    response_json = response.json()
    new_api_key = response_json["user"]["api_key"]

    logger.info("New API key: {}".format(new_api_key[:5]))

    return new_api_key


def get_space_guid(token, space):
    space_guid = ""

    error_message = """Error occured when retrieving space GUID during the execution of the
        environment variable modification script."""

    header = {
        "Authorization": token,
    }

    data = {
        "names": [space.lower(), ]
    }

    url = "https://api.fr.cloud.gov/v3/spaces"

    response = requests.get(url, params=data, headers=header)

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as error:
        if response.status_code == 401:
            logger.error("Token is invalid, please ensure you are logged in")
        logger.error(error_message)
        logger.error(error)
        raise

    response_json = response.json()

    if response_json["resources"][0]["name"] == space.lower():
        space_guid = response_json["resources"][0]["guid"]

    if space_guid == "":
        raise Exception("Space GUID not found")

    return space_guid


def get_service_instance_guid(token, space_guid, service_instance_name):
    GUID = ""

    error_message = """Error occured when retrieving service instance GUID during the
        execution of the environment variable modification script."""

    header = {
        "Authorization": token,
    }

    data = {
        "names": [service_instance_name,],
        "space_guids": [space_guid,]
    }

    url = "https://api.fr.cloud.gov/v3/service_instances"

    response = requests.get(url, params=data, headers=header)

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as error:
        if response.status_code == 401:
            logger.error("Token is invalid, please ensure you are logged in")
        logger.error(error_message)
        logger.error("Error occured with retrieving service instances: {}".format(error))
        raise

    response_json = response.json()

    if response_json["resources"][0]["name"] == service_instance_name:
        GUID = response_json["resources"][0]["guid"]

    if GUID == "":
        logger.error(error_message)
        raise Exception("Service instance GUID not found for service instance: {}".format(service_instance_name))

    return GUID


def get_credentials_by_guid(token, GUID):

    error_message = """Error occured when retrieving credentials during the
        execution of the environment variable modification script."""

    header = {
        "Authorization": token,
    }

    url = "https://api.fr.cloud.gov/v3/service_instances/{}/credentials".format(GUID)

    response = requests.get(url, headers=header)

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as error:
        if response.status_code == 401:
            logger.error("Token is invalid, please ensure you are logged in")
        logger.error(error_message)
        logger.error("Error occured with retrieving credentials: {}".format(error))
        raise

    creds = response.json()

    return creds


def update_credentials(creds, update_data):

    if type(update_data) is dict:
        creds.update(update_data)
    else:
        if update_data in creds:
            del creds[update_data]
        else:
            raise Exception("Error, key does not exist in credentials")

    return {"credentials": creds}


def update_credentials_by_guid(token, GUID, merged_creds):
    error_message = """Error occured when updating environment
        variables during the execution of the environment variable modification script."""

    header = {
        "Authorization": token,
        "Content-Type": "application/json"
    }

    url = "https://api.fr.cloud.gov/v3/service_instances/{}".format(GUID)

    response = requests.patch(url, json=merged_creds, headers=header)

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as error:
        if response.status_code == 401:
            logger.error("Token is invalid, please ensure you are logged in")
        logger.error(error_message)
        logger.error("Error occured with updating credentials: {}".format(error))
        raise


def check_token(token):
    error_message = """An error occurred while checking the bearer token
        during the execution of the environment variable modification script."""

    header = {
        "Authorization": token,
        "Content-Type": "application/json"
    }

    url = "https://api.fr.cloud.gov/v3/routes"

    response = requests.get(url, headers=header)

    try:
        response.raise_for_status()
    except requests.exceptions.HTTPError as error:
        if response.status_code == 401:
            logger.error("Token is invalid, please ensure you are logged in")
        logger.error(error_message)
        logger.error("Error occured with updating credentials: {}".format(error))
        raise


def get_token():

    output = subprocess.check_output('cf oauth-token', shell=True)
    token = output.decode("utf-8")
    token = token.replace('\n', '')

    return token


def check_slack_hook():
    slack_hook = env.get_credential("SLACK_HOOK")

    if slack_hook is None:
        logger.error("Error, please set SLACK_HOOK environment variable")
        raise


def get_validated_token():
    check_slack_hook()
    token = get_token()
    check_token(token)

    return token


def add_log_to_cloud(log_message, space, org="fec-beta-fec"):
    log_message = log_message.replace("'", "")

    cf_command = f"cf run-task api --command \"echo '{log_message}'\" --name log-env-change"
    target_command = f"cf target -s {space} -o {org}"

    try:
        subprocess.run(target_command, shell=True, check=True, text=True)
        subprocess.run(cf_command, shell=True, check=True, text=True)
    except subprocess.CalledProcessError as error:
        logger.error("Failed to add logs to cloud.gov")
        logger.error("Error: {}".format(error.stderr))
        raise


def add_update_remove_env_var(space, service_instance_name, key_to_change, value_to_add=None):
    token = get_validated_token()

    if value_to_add is None:  # remove key if no value is passed in
        message = update_env_vars(space, service_instance_name, token, key_to_change)
    else:  # add or update env variable
        message = update_env_vars(space, service_instance_name, token, {key_to_change: value_to_add})

    add_log_to_cloud(message, space)


def create_and_update_public_api_key(
        space,
        service_instance_name,
        token,
        first_rate_limit,
        first_rate_limit_duration,
        second_rate_limit,
        second_rate_limit_duration):

    check_token(token)

    new_api_key = create_public_api_key(
        space,
        first_rate_limit,
        first_rate_limit_duration,
        second_rate_limit,
        second_rate_limit_duration)

    update_env_vars(space, service_instance_name, token, {"FEC_WEB_API_KEY_PUBLIC": new_api_key})


def update_env_vars(space, service_instance_name, token, credentials):

    logger.info("Updating environment variable(s) for {} service instance in {} space."
                .format(service_instance_name, space))

    space_guid = get_space_guid(token, space)

    service_guid = get_service_instance_guid(token, space_guid, service_instance_name)

    creds = get_credentials_by_guid(token, service_guid)

    merged_creds = update_credentials(creds, credentials)

    update_credentials_by_guid(token, service_guid, merged_creds)

    credentials = credentials if isinstance(credentials, str) else list(credentials)[0]

    message = "Environment variable '{}' has been modified for service instance '{}' in {} space".format(
        credentials,
        service_instance_name,
        space)

    slack_message(message)

    logger.info(message)

    return message


def cf_startup():
    """Migrate schemas on `cf push`."""
    check_config()
    if env.index == "0":
        subprocess.Popen(["python", "cli.py", "refresh_materialized"])


def slack_message(message):
    """ Sends a message to the bots channel. you can add this command to ping you when a task is done, etc.
    run ./manage.py slack_message 'The message you want to post'
    """
    post_to_slack(message, "#bots")


def export_parquet(table_name, transaction_periods=(), output_dir=None, limit=None, all_transaction_periods=False):
    if table_name not in parquet_export.TABLES:
        error_message = "Unknown table {}. Choose from {}".format(table_name, sorted(parquet_export.TABLES))
    # elif limit and not output_dir:
    #    error_message = "--limit can only be used with --output-dir"
    elif bool(transaction_periods) == all_transaction_periods:
        error_message = "Use either --transaction-period or --all-transaction-periods"
    else:
        error_message = None
    if error_message:
        logger.error(error_message)
        raise ValueError(error_message)

    lock = None
    if output_dir:
        output_dir = os.path.expanduser(output_dir)
    else:
        lock = get_redis_instance().lock(parquet_export.LOCK_NAME, timeout=parquet_export.LOCK_TIMEOUT)
        if not lock.acquire(blocking=False):
            error_message = "Another Parquet export is running. Try again when it finishes."
            logger.error(error_message)
            raise RuntimeError(error_message)

    results = []
    try:
        with db.engine.connect() as connection:
            if all_transaction_periods:
                transaction_periods = parquet_export.get_transaction_periods()
            for transaction_period in transaction_periods:
                logger.info("Exporting {} transaction period {} to Parquet...".format(table_name, transaction_period))
                result = parquet_export.export_transaction_period(
                    connection, table_name, transaction_period, output_dir, limit)
                logger.info("Exported {} transaction period {}: {} rows in {} files, {} MB, {} seconds.".format(
                    table_name, transaction_period, result["rows"], result["files"], result["mb"], result["seconds"]))
                results.append(result)
                if lock:
                    lock.reacquire()
    finally:
        if lock:
            try:
                lock.release()
            except LockError:
                logger.warning("The Parquet export lock had already expired.")
    return results
