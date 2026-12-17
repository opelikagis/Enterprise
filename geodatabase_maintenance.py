# Courtesy of ESRI Australia
# https://esriaustraliatechblog.wordpress.com/2020/12/22/basic-enterprise-geodatabase-maintenance/
# For replicas visit https://esriaustraliatechblog.wordpress.com/2021/07/06/faq-what-is-the-correct-workflow-to-achieve-a-full-compress-in-a-versioned-geodatabase-using-replicas/

# Other references
# https://desktop.arcgis.com/en/arcmap/latest/manage-data/geodatabases/recommended-version-administration-workflow.htm
# https://desktop.arcgis.com/en/arcmap/latest/manage-data/geodatabases/using-python-scripting-to-batch-reconcile-and-post-versions.htm
# https://sspinnovations.com/blog/very-simple-automated-sde-database-maintenance/
# https://doc.esri.com/en/arcgis-pro/latest/help/data/geodatabases/overview/reconcile-and-post-edits-to-a-version.html
# https://doc.esri.com/en/arcgis-pro/3.7/help/data/geodatabases/overview/using-python-scripting-to-batch-reconcile-and-post-versions.html

# -----------------------------------------------------------------------------
# CHANGE LOG - RECONCILE AND POST UPDATE
# -----------------------------------------------------------------------------
# Applies to: TRADITIONAL versioning only. Branch versioning cannot be
# reconciled/posted through a .sde connection file, so this script does not
# support it.
#
# What changed:
#   1. Each direct child version of TARGET_VERSION (grandchildren are ignored)
#      is now reconciled AND posted to TARGET_VERSION in one ReconcileVersions
#      call (with_post="POST"). Before this update the script reconciled only.
#   2. Posting only happens when NO conflicts exist:
#        - abort_if_conflicts="ABORT_CONFLICTS" stops the reconcile (and
#          therefore the post) for any version where conflicts are found.
#        - conflict_definition="BY_OBJECT" means any change to the same
#          row/feature in both the edit version and the target is a conflict.
#        - acquire_locks="LOCK_ACQUIRED" is required when posting. It stops
#          the target version from changing between the reconcile and post.
#        - with_delete="KEEP_VERSION" means versions are NEVER deleted.
#   3. Results are classified by ArcPy max severity:
#        - 0 (no warnings/errors)  -> reconciled AND posted.
#        - 1 (warnings)            -> treated as NOT posted, review required.
#                                     ABORT_CONFLICTS reports conflicts as a
#                                     warning, so a warning may mean the
#                                     reconcile was aborted and nothing posted.
#        - 2 (errors) / exception  -> failed, NOT posted.
#   4. Second-pass reconcile (no post): if at least one version was posted,
#      every child version is reconciled again (NO_POST) so versions that were
#      reconciled before a later post also receive those posted edits. This
#      allows Compress to remove more states.
#   5. ReconcileVersions writes its own log (out_log) for every version and
#      pass to the logs folder. Those logs are attached to the email.
#   6. The email now lists posted versions and a new "Versions not posted"
#      section.
# -----------------------------------------------------------------------------


from dataclasses import dataclass, field
from email.message import EmailMessage
import logging
from logging.handlers import RotatingFileHandler
import re
import smtplib
import ssl
import sys
from pathlib import Path
from typing import List, Optional

import arcpy


LOG_NAME = "geodatabase_management-task.log"
SCRIPT_DIR = Path(__file__).resolve().parent
LOG_DIR = SCRIPT_DIR / "logs"
LOG_FILE = LOG_DIR / LOG_NAME
# Prefix for the Esri ReconcileVersions logs (out_log) written to LOG_DIR.
# One file per version per pass. Files are overwritten on each run.
RECONCILE_LOG_PREFIX = "reconcile_"


class SDEExistsError(Exception):
    def __init__(self, connection):
        super().__init__(f"{connection} does not exist!")


@dataclass()
class EmailConfig:
    enabled: bool = False
    smtp_server: str = "OPLSMTP.opelika.net"
    smtp_port: int = 25
    sender: str = ""
    recipients: List[str] = field(default_factory=list)
    subject_prefix: str = "Geodatabase Management Task"
    #username: Optional[str] = None
    #password: Optional[str] = None
    use_tls: bool = True


@dataclass()
class MaintenanceConfig:
    data_owner_sde: str
    gdb_admin_sde: str
    target_version: str
    email: EmailConfig = field(default_factory=EmailConfig)


@dataclass()
class MaintenanceResult:
    status: str = "Started"
    reconciled_versions: List[str] = field(default_factory=list)
    warning_versions: List[str] = field(default_factory=list)
    conflict_versions: List[str] = field(default_factory=list)
    failed_versions: List[str] = field(default_factory=list)
    # Versions successfully reconciled AND posted to the target version.
    # (Field name kept as "posted_replicas" for compatibility.)
    posted_replicas: List[str] = field(default_factory=list)
    # Versions that were NOT posted (warnings, conflicts, or failures).
    # Each one needs manual review before it can be posted.
    not_posted_versions: List[str] = field(default_factory=list)
    # Paths of the Esri ReconcileVersions log files (out_log) for this run.
    reconcile_logs: List[str] = field(default_factory=list)


def configure_logging() -> logging.Logger:
    """Configure console and rotating file logging for the maintenance task."""
    LOG_DIR.mkdir(exist_ok=True)

    logger = logging.getLogger("geodatabase_management_task")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=5_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger


def get_arcpy_messages() -> str:
    """Return ArcPy geoprocessing messages when available."""
    try:
        return arcpy.GetMessages()
    except Exception:
        return "No ArcPy messages available."


def build_reconcile_log_path(version: str, run_label: str) -> Path:
    """Return the out_log path for one ReconcileVersions call.

    Version names such as '"DOMAIN\\user".edits' can contain characters that
    are not valid in file names, so anything other than letters, digits,
    underscores, and hyphens is replaced with an underscore.

    Args:
        version: Name of the version being reconciled.
        run_label: Which pass the log belongs to, e.g. "post" or "second_pass".

    Returns:
        Path inside LOG_DIR, e.g. logs/reconcile_post_SDE_editor1.log
    """
    safe_version = re.sub(r"[^A-Za-z0-9_-]+", "_", version).strip("_")
    return LOG_DIR / f"{RECONCILE_LOG_PREFIX}{run_label}_{safe_version}.log"


def send_log_email(settings: MaintenanceConfig, result: MaintenanceResult, logger: logging.Logger):
    """Email the maintenance result and attach the generated log files.

    Attaches the main task log plus every Esri ReconcileVersions log
    (out_log) produced during this run.
    """
    email_settings = settings.email

    if not email_settings.enabled:
        logger.info("Email notification skipped because email.enabled is False.")
        return

    if not email_settings.smtp_server:
        logger.warning("Email notification skipped because smtp_server is not configured.")
        return

    if not email_settings.sender:
        logger.warning("Email notification skipped because sender is not configured.")
        return

    if not email_settings.recipients:
        logger.warning("Email notification skipped because recipients are not configured.")
        return

    subject = f"{email_settings.subject_prefix}: {result.status}"
    body = "\n".join(
        [
            f"Status: {result.status}",
            f"Target version: {settings.target_version}",
            "",
            "Reconciled versions:",
            ", ".join(result.reconciled_versions) if result.reconciled_versions else "None",
            "",
            "Versions reconciled with warnings:",
            ", ".join(result.warning_versions) if result.warning_versions else "None",
            "",
            "Versions with conflicts or failed reconcile:",
            ", ".join(result.conflict_versions) if result.conflict_versions else "None",
            "",
            "Failed versions:",
            ", ".join(result.failed_versions) if result.failed_versions else "None",
            "",
            # Versions reconciled with no conflicts and posted to the target.
            "Posted replicas/versions:",
            ", ".join(result.posted_replicas)
            if result.posted_replicas
            else "None. No versions were posted to the target version.",
            "",
            # Versions skipped for posting because of warnings, conflicts,
            # or failures. These need manual review. Versions are never
            # deleted by this script (KEEP_VERSION).
            "Versions not posted (review required):",
            ", ".join(result.not_posted_versions) if result.not_posted_versions else "None",
            "",
            f"Log file: {LOG_FILE}",
        ]
    )

    message = EmailMessage()
    message["From"] = email_settings.sender
    message["To"] = ", ".join(email_settings.recipients)
    message["Subject"] = subject
    message.set_content(body)

    if LOG_FILE.exists():
        message.add_attachment(
            LOG_FILE.read_bytes(),
            maintype="text",
            subtype="plain",
            filename=LOG_NAME,
        )
    else:
        logger.warning("Log file does not exist and could not be attached: %s", LOG_FILE)

    # Attach each Esri ReconcileVersions log (out_log) written during this run.
    for reconcile_log in result.reconcile_logs:
        reconcile_log_path = Path(reconcile_log)
        if reconcile_log_path.exists():
            message.add_attachment(
                reconcile_log_path.read_bytes(),
                maintype="text",
                subtype="plain",
                filename=reconcile_log_path.name,
            )
        else:
            logger.warning(
                "Reconcile log does not exist and could not be attached: %s",
                reconcile_log_path,
            )

    try:
        with smtplib.SMTP(
            email_settings.smtp_server,
            email_settings.smtp_port,
            timeout=30
        ) as server:
            server.ehlo()
            server.send_message(message)

    except smtplib.SMTPException as exc:
        raise RuntimeError(
            f"Unable to send email through "
            f"{email_settings.smtp_server}:{email_settings.smtp_port}. "
            f"SMTP error: {exc}"
        ) from exc


def run(settings: MaintenanceConfig):
    logger = configure_logging()
    result = MaintenanceResult()

    try:
        # region Setup
        LOG_DIR.mkdir(exist_ok=True)
        # Connect using data owner. If > 1 exist, script will need modification.
        # Connect using geodatabase admin user
        logger.info("Setup complete.")
        logger.debug("Log file created at: %s", LOG_FILE)
        # endregion

        # region Connection validation
        logger.info("Connection validation starting.")
        logger.debug("Validating data owner SDE connection: %s", settings.data_owner_sde)
        if not arcpy.Exists(settings.data_owner_sde):
            raise SDEExistsError(settings.data_owner_sde)

        logger.debug("Validating geodatabase admin SDE connection: %s", settings.gdb_admin_sde)
        if not arcpy.Exists(settings.gdb_admin_sde):
            raise SDEExistsError(settings.gdb_admin_sde)
        logger.info("Connection validation complete.")
        # endregion

        # region GDB owner maintenance
        logger.info("GDB owner maintenance starting.")

        # Set the workspace
        arcpy.env.workspace = settings.gdb_admin_sde
        arcpy.env.overwriteOutput = True
        logger.info("Workspace: %s", arcpy.env.workspace)

        # Sometimes a stale connection can cause issues with versioning.
        logger.info("Clearing workspace cache.")
        arcpy.ClearWorkspaceCache_management()
        logger.info("Workspace cache cleared.")

        # Block new connections to the database.
        logger.info("Blocking new database connections.")
        arcpy.AcceptConnections(settings.gdb_admin_sde, False)
        logger.info("DB no longer accepting connections.")

        # Disconnect all users from the database.
        logger.info("Disconnecting all users from DB.")
        arcpy.DisconnectUser(settings.gdb_admin_sde, "ALL")
        logger.info("All users disconnected from DB.")

        # Get a list of versions to pass into the ReconcileVersions tool.
        # Only reconcile versions that are children of TARGET_VERSION
        logger.info("Listing child versions for target version: %s", settings.target_version)
        version_list = [
            version.name
            for version in arcpy.da.ListVersions(settings.gdb_admin_sde)
            if version.parentVersionName == settings.target_version
        ]
        logger.debug("Child versions found: %s", version_list)

        # region Reconcile and post (first pass)
        # Execute the ReconcileVersions tool once per child version.
        # Each call reconciles the version with TARGET_VERSION and, ONLY if no
        # conflicts are found, posts the version's edits to TARGET_VERSION.
        #   - ABORT_CONFLICTS: if conflicts exist the reconcile is aborted, so
        #     nothing is posted for that version.
        #   - BY_OBJECT: any change to the same row/feature is a conflict.
        #   - FAVOR_TARGET_VERSION: required argument; not applied in practice
        #     because the reconcile aborts when conflicts are found.
        #   - LOCK_ACQUIRED: required when posting; keeps the target version
        #     from changing between the reconcile and the post.
        #   - POST: post edits to TARGET_VERSION after a clean reconcile.
        #   - KEEP_VERSION: versions are never deleted by this script.
        #   - out_log: Esri's own reconcile log, written to LOG_DIR.
        # Versions are processed one at a time so each one gets its own
        # result, and a failure in one version does not stop the others.
        if version_list:
            logger.info("Versions to be reconciled and posted: %s", ", ".join(version_list))
            for version in version_list:
                logger.info("Reconciling and posting version: %s", version)
                reconcile_log = build_reconcile_log_path(version, "post")
                result.reconcile_logs.append(str(reconcile_log))
                logger.debug("Reconcile log for '%s': %s", version, reconcile_log)
                try:
                    arcpy.ReconcileVersions_management(
                        settings.gdb_admin_sde,
                        "ALL_VERSIONS",
                        settings.target_version,
                        [version],
                        acquire_locks="LOCK_ACQUIRED",
                        abort_if_conflicts="ABORT_CONFLICTS",
                        conflict_definition="BY_OBJECT",
                        conflict_resolution="FAVOR_TARGET_VERSION",
                        with_post="POST",
                        with_delete="KEEP_VERSION",
                        out_log=str(reconcile_log),
                    )
                    messages = get_arcpy_messages()
                    severity = arcpy.GetMaxSeverity()
                    logger.debug("ArcPy reconcile/post messages for '%s':\n%s", version, messages)

                    if severity == 0:
                        # Clean reconcile with no conflicts -> edits posted.
                        result.reconciled_versions.append(version)
                        result.posted_replicas.append(version)
                        logger.info(
                            "Version '%s' reconciled and posted to '%s' successfully.",
                            version,
                            settings.target_version,
                        )
                    elif severity == 1:
                        # Warnings. ABORT_CONFLICTS reports conflicts as a
                        # warning, so treat this version as NOT posted and
                        # flag it for manual review.
                        result.reconciled_versions.append(version)
                        result.warning_versions.append(version)
                        result.not_posted_versions.append(version)
                        logger.warning(
                            "Version '%s' reconciled with warnings and was NOT posted. "
                            "Review required (possible conflicts):\n%s",
                            version,
                            messages,
                        )
                    else:
                        # Errors -> reconcile failed, nothing posted.
                        result.conflict_versions.append(version)
                        result.failed_versions.append(version)
                        result.not_posted_versions.append(version)
                        logger.error(
                            "Version '%s' reconcile failed and was NOT posted:\n%s",
                            version,
                            messages,
                        )

                except Exception:
                    result.conflict_versions.append(version)
                    result.failed_versions.append(version)
                    result.not_posted_versions.append(version)
                    logger.exception("Version '%s' reconcile failed and was NOT posted.", version)
                    logger.error("ArcPy error messages:\n%s", get_arcpy_messages())

            logger.info(
                "Reconcile and post complete. Posted: %s. Not posted: %s.",
                ", ".join(result.posted_replicas) if result.posted_replicas else "None",
                ", ".join(result.not_posted_versions) if result.not_posted_versions else "None",
            )
            # endregion

            # region Second-pass reconcile (no post)
            # Versions reconciled early in the first pass do not contain edits
            # that were posted later in the same pass. Reconciling every child
            # version again (without posting) brings them all up to date with
            # TARGET_VERSION, which lets Compress remove more states.
            # Skipped when nothing was posted, because TARGET_VERSION did not
            # change. NO_LOCK_ACQUIRED and NO_POST are used because nothing is
            # posted in this pass.
            if result.posted_replicas:
                logger.info("Second-pass reconcile (no post) starting.")
                for version in version_list:
                    logger.info("Second-pass reconciling version: %s", version)
                    reconcile_log = build_reconcile_log_path(version, "second_pass")
                    result.reconcile_logs.append(str(reconcile_log))
                    logger.debug("Second-pass reconcile log for '%s': %s", version, reconcile_log)
                    try:
                        arcpy.ReconcileVersions_management(
                            settings.gdb_admin_sde,
                            "ALL_VERSIONS",
                            settings.target_version,
                            [version],
                            acquire_locks="NO_LOCK_ACQUIRED",
                            abort_if_conflicts="ABORT_CONFLICTS",
                            conflict_definition="BY_OBJECT",
                            conflict_resolution="FAVOR_TARGET_VERSION",
                            with_post="NO_POST",
                            with_delete="KEEP_VERSION",
                            out_log=str(reconcile_log),
                        )
                        messages = get_arcpy_messages()
                        severity = arcpy.GetMaxSeverity()
                        logger.debug(
                            "ArcPy second-pass reconcile messages for '%s':\n%s",
                            version,
                            messages,
                        )

                        if severity == 0:
                            logger.info("Version '%s' second-pass reconcile succeeded.", version)
                        elif severity == 1:
                            logger.warning(
                                "Version '%s' second-pass reconcile completed with warnings "
                                "(possible conflicts):\n%s",
                                version,
                                messages,
                            )
                        else:
                            result.failed_versions.append(f"{version} (second-pass reconcile)")
                            logger.error(
                                "Version '%s' second-pass reconcile failed:\n%s",
                                version,
                                messages,
                            )

                    except Exception:
                        result.failed_versions.append(f"{version} (second-pass reconcile)")
                        logger.exception("Version '%s' second-pass reconcile failed.", version)
                        logger.error("ArcPy error messages:\n%s", get_arcpy_messages())
                logger.info("Second-pass reconcile complete.")
            else:
                logger.info("Second-pass reconcile skipped because no versions were posted.")
            # endregion
        else:
            logger.info("No versions to reconcile or post.")

        # Run the compress tool.
        logger.info("Compressing DB.")
        arcpy.Compress_management(settings.gdb_admin_sde)
        logger.info("DB compressed.")

        # Update statistics and indexes for the system tables
        # Note: to use the "SYSTEM" option, user must be a geodatabase or DB admin.
        # Rebuild indexes on all (including system) tables
        logger.info("Rebuilding indexes on system tables.")
        arcpy.RebuildIndexes_management(settings.gdb_admin_sde, "SYSTEM", "", "ALL")
        logger.info("Indexes rebuilt on system tables.")

        # Update statistics on all (including system) tables
        logger.info("Updating statistics on system tables.")
        arcpy.AnalyzeDatasets_management(
            settings.gdb_admin_sde,
            "SYSTEM",
            "",
            "ANALYZE_BASE",
            "ANALYZE_DELTA",
            "ANALYZE_ARCHIVE",
        )
        logger.info("Statistics updated on system tables.")

        arcpy.AcceptConnections(settings.gdb_admin_sde, True)
        logger.info("DB accepting connections again.")

        logger.info("GDB owner maintenance complete.")

        # endregion

        # region Data owner maintenance
        logger.info("Data owner maintenance starting.")

        # Set a variable for the workspace
        arcpy.env.workspace = settings.data_owner_sde
        logger.info("Workspace: %s", arcpy.env.workspace)

        # Get a list of datasets owned by the data owner user

        # Get a list of all the datasets the user has access to.
        # Get all tables, feature classes and raster datasets owned by the current user.
        logger.info("Listing tables, feature classes, and raster datasets for data owner maintenance.")
        data_list = [
            *arcpy.ListTables(),
            *arcpy.ListFeatureClasses(),
            *arcpy.ListRasters(),
        ]
        # Next, for feature datasets owned by the current user
        # get all of the feature classes and add them to the master list.
        for dataset in arcpy.ListDatasets():
            logger.debug("Listing feature classes in feature dataset: %s", dataset)
            data_list += arcpy.ListFeatureClasses(feature_dataset=dataset)

        if data_list:
            data_list = list(set(data_list))
            logger.info("%s datasets found for maintenance.", len(data_list))
            logger.debug("Datasets: %s", ", ".join(data_list))

            # Rebuild indexes and analyze the data owner tables
            logger.info("Rebuilding indexes for data owner datasets.")
            arcpy.RebuildIndexes_management(
                arcpy.env.workspace, "NO_SYSTEM", data_list, "ALL"
            )
            logger.info("Indexes rebuilt.")

            logger.info("Analyzing data owner datasets.")
            arcpy.AnalyzeDatasets_management(
                arcpy.env.workspace,
                "NO_SYSTEM",
                data_list,
                "ANALYZE_BASE",
                "ANALYZE_DELTA",
                "ANALYZE_ARCHIVE",
            )
            logger.info("Datasets analyzed.")
            logger.info("Data owner maintenance complete.")
        else:
            logger.info("No datasets to maintain.")

        # endregion

        result.status = "Completed Successfully"
        logger.info("Database maintenance completed successfully.")

    except Exception:
        result.status = "Failed"
        logger.exception("Database maintenance failed.")
        logger.error("ArcPy error messages:\n%s", get_arcpy_messages())
        raise
    finally:
        try:
            arcpy.AcceptConnections(settings.gdb_admin_sde, True)
            logger.info("DB accepting connections again.")
        except Exception:
            logger.exception("Failed to re-enable DB connections.")

        send_log_email(settings, result, logger)
        logging.shutdown()

# Example only. Update the values below for the target environment before running.
if __name__ == "__main__":
    config = MaintenanceConfig(
        data_owner_sde=r"C:\Scripts\egdb_management\gis-sde.sde",
        gdb_admin_sde=r"C:\Scripts\egdb_management\gis-sde.sde",
        target_version="sde.DEFAULT",
        email=EmailConfig(
            enabled=True,
            smtp_server="OPLSMTP.opelika.net",
            smtp_port=25,
            sender="gis@opelika-al.gov",
            recipients=["jabush@opelika-al.gov", "kornbaum@geomarvel.com"],
            #username="gis-admin@example.com",
            #password="replace-with-secure-password-or-token",
            use_tls=True,
        ),
    )
    run(config)
