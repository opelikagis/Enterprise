# ============================================================================
# OpenData_Management_Script.py
#
# Purpose:
#   1. Open an existing ArcGIS Pro project without changing its configuration.
#   2. Confirm that the configured map layer references the expected enterprise
#      geodatabase feature class.
#   3. Create a temporary service definition from the existing map.
#   4. Update the existing Service Definition item using its Portal item ID.
#   5. Overwrite the existing hosted feature layer.
#   6. Preserve the existing Portal item properties and sharing.
#   7. Write a log file to a "logs" folder beside this script.
#   8. Email the success or failure result with the log attached.
#
# Requirements:
#   - Run with the ArcGIS Pro Python environment.
#   - ArcGIS Pro and the ArcGIS API for Python must be installed.
#   - The ArcGIS Enterprise account must own, or be permitted to update,
#     both the hosted feature layer and Service Definition items.
#   - The Windows account running Task Scheduler must have access to:
#       * The ArcGIS Pro project
#       * The enterprise geodatabase connection
#       * The script directory
#       * The SMTP server
# ============================================================================                                         
# Imports packages
import logging
import os
import shutil
import smtplib
import sys
import tempfile
import traceback
from copy import deepcopy
from datetime import datetime
from email.message import EmailMessage
from email.mime.text import MIMEText
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from pathlib import Path

import arcpy
from arcgis.gis import GIS
from arcgis.features import FeatureLayerCollection

# 1. ArcGIS Enterprise connection
ENTERPRISE_URL = "https://explore.opelika-al.gov/portal"
PORTAL_USERNAME = "portaladmin"
PORTAL_PASSWORD = "ecKBcYXRc8A7mLZoHBHc"

# Existing configured ArcGIS Pro project.
APRX_PATH = Path(r"C:\scripts\opendata_management\opendata\opendata.aprx")

# Service configurations.
# Add one dictionary for each hosted feature service that this script updates.
SERVICE_CONFIGS = [
    
    { # Addresses
        "map_name": "Addresses_Map",
        "layer_name": "Addresses",
        "enterprise_feature_class": Path(r"C:\scripts\opendata_management\opendata\opendata-sde.sde\SDE.Basemap\SDE.Main_Addresses_Only"),
        "hosted_feature_layer_item_id": "769d8882eb524f25ab3fdc6120affc68",
        "service_definition_item_id": "8af320fdd8e647b9a45a8b8b5babc713",
        "service_name": "Addresses"
    },
    { # Railroads
        "map_name": "Railroads_Map",
        "layer_name": "Railroads",
        "enterprise_feature_class": Path(r"C:\scripts\opendata_management\opendata\opendata-sde.sde\SDE.Basemap\SDE.Railroads"),
        "hosted_feature_layer_item_id": "6b257b48c6e84d05b2e7be8878ba26e4",
        "service_definition_item_id": "70e5f46841684942afd6af4eaa0dd6b1",
        "service_name": "Railroads"
    },
    { # Streets
        "map_name": "Streets_Map",
        "layer_name": "Streets",
        "enterprise_feature_class": Path(r"C:\scripts\opendata_management\opendata\opendata-sde.sde\SDE.Basemap\SDE.Master_Streets"),
        "hosted_feature_layer_item_id": "382f2e6587734f33a1e51f658295a3fa",
        "service_definition_item_id": "ea1337999b044bc78aba6945d98be0e4",
        "service_name": "Streets"
    },
    { # Opelika Township and Range
        "map_name": "OpelikaTownshipandRange_Map",
        "layer_name": "Opelika Township and Range",
        "enterprise_feature_class": Path(r"C:\scripts\opendata_management\opendata\opendata-sde.sde\SDE.Basemap\SDE.Township_Range"),
        "hosted_feature_layer_item_id": "adaacb09c49d473d90dea512a59ac08e",
        "service_definition_item_id": "191573a840404396b856ef56924bd280",
        "service_name": "Opelika Township and Range"
    },
    { # Opelika Right Of Way
        "map_name": "OpelikaRightOfWay_Map",
        "layer_name": "Opelika Right Of Way",
        "enterprise_feature_class": Path(r"C:\scripts\opendata_management\opendata\opendata-sde.sde\SDE.Basemap\SDE.Opelika_RightOfWays"),
        "hosted_feature_layer_item_id": "4ad094ec37564adea6700ebeacda3ad4",
        "service_definition_item_id": "f66ec18008fe4295acea6035c9cc7a32",
        "service_name": "Opelika Right Of Way"
    },
    { # Opelika Water Features
        "map_name": "OpelikaWaterFeatures_Map",
        "layer_name": "Opelika Water Features",
        "enterprise_feature_class": Path(r"C:\scripts\opendata_management\opendata\opendata-sde.sde\SDE.Basemap\SDE.Master_Water_Features"),
        "hosted_feature_layer_item_id": "4ad094ec37564adea6700ebeacda3ad4",
        "service_definition_item_id": "f66ec18008fe4295acea6035c9cc7a32",
        "service_name": "Opelika Water Features"
    },
    { # Opelika City Limits
        "map_name": "OpelikaCityLimits_Map",
        "layer_name": "Opelika City Limits",
        "enterprise_feature_class": Path(r"C:\scripts\opendata_management\opendata\opendata-sde.sde\SDE.Basemap\SDE.CityLimitsPos"),
        "hosted_feature_layer_item_id": "9bd811caf22a40bcbb5bbfb41429e919",
        "service_definition_item_id": "df63ec78b8014ff3b4c4c1d8d9de9a4a",
        "service_name": "Opelika City Limits"
    }
    # Copy the dictionary above and update the six values for each additional
    # map, layer, feature class, hosted feature layer, and Service Definition.
]

# The ArcGIS Enterprise server folder name.
PORTAL_FOLDER = "Open Data"

# The script verifies the ArcGIS Pro layer's current data source.
REQUIRE_EXISTING_LAYER_SOURCE = False

# Sharing configuration
# Set to True to preserve the hosted feature layer's current sharing exactly.
PRESERVE_EXISTING_SHARING = True

# These settings are used only when PRESERVE_EXISTING_SHARING is False.
SHARE_WITH_EVERYONE = False
SHARE_WITH_ORGANIZATION = True

# SMTP email configuration
SMTP_SERVER = "OPLSMTP.opelika.net"
SMTP_PORT = 25
EMAIL_FROM = "gis@opelika-al.gov"
EMAIL_TO = ["kornbaum@geomarvel.com","jabush@opelika-al.gov"]

# 2. LOGGING CONFIGURATION
SCRIPT_PATH = Path(__file__).resolve()
SCRIPT_DIRECTORY = SCRIPT_PATH.parent

LOG_DIRECTORY = SCRIPT_DIRECTORY / "logs"
LOG_DIRECTORY.mkdir(parents=True, exist_ok=True)

RUN_TIMESTAMP = datetime.date.today()

# The requested log name is retained, with a timestamp added so weekly logs
# are not overwritten.
LOG_FILE = LOG_DIRECTORY / (f"OpenData_Management_Script_{RUN_TIMESTAMP}.log")


def configure_logging():
    """Configure logging to write to both the log file and the console."""

    logger = logging.getLogger("OpenData_Management")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S")

    file_handler = logging.FileHandler(
        LOG_FILE,
        mode="a",
        encoding="utf-8")

    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)

    return logger

LOGGER = configure_logging()

# 3. VALIDATION FUNCTIONS
def validate_configuration():
    """
    Validate required local paths and configuration values before publishing.
    """

    LOGGER.info("Validating script configuration.")

    if not APRX_PATH.exists():
        raise FileNotFoundError(f"ArcGIS Pro project was not found: {APRX_PATH}")

    if not SERVICE_CONFIGS:
        raise ValueError("At least one service must be configured in SERVICE_CONFIGS.")

    if not ENTERPRISE_URL.lower().startswith("https://"):
        raise ValueError("ENTERPRISE_URL should use HTTPS.")

    placeholder_values = [
        PORTAL_USERNAME,
        PORTAL_PASSWORD,
        SMTP_SERVER,
        EMAIL_FROM]

    required_keys = [
        "map_name",
        "layer_name",
        "enterprise_feature_class",
        "hosted_feature_layer_item_id",
        "service_definition_item_id",
        "service_name"]

    for service_config in SERVICE_CONFIGS:
        for key in required_keys:
            if key not in service_config:
                raise ValueError(f"SERVICE_CONFIGS entry is missing required key: {key}")

            placeholder_values.append(service_config[key])

        enterprise_feature_class = service_config["enterprise_feature_class"]

        if not arcpy.Exists(str(enterprise_feature_class)):
            raise FileNotFoundError(
                "Enterprise geodatabase feature class was not found or is not "
                f"accessible: {enterprise_feature_class}")

    for value in placeholder_values:
        if not value or "UPDATE_" in str(value):
            raise ValueError("One or more required production settings still contain an "
                            f"UPDATE_ placeholder. Problem value: {value}")

    if not EMAIL_TO:
        raise ValueError("At least one email recipient must be entered in EMAIL_TO.")

    LOGGER.info("Configuration validation completed successfully.")


def get_project_map_and_layer(project, service_config):
    """
    Return the configured map and layer from the existing ArcGIS Pro project.

    The project is opened for reading and publishing. This function does not
    save the project.
    """

    map_name = service_config["map_name"]
    layer_name = service_config["layer_name"]
    enterprise_feature_class = service_config["enterprise_feature_class"]

    matching_maps = project.listMaps(map_name)

    if not matching_maps:
        raise ValueError(f"Map '{map_name}' was not found in {APRX_PATH}.")

    if len(matching_maps) > 1:
        raise ValueError(f"More than one map named '{map_name}' was found.")

    map_object = matching_maps[0]

    matching_layers = [
        layer
        for layer in map_object.listLayers()
        if layer.name == layer_name]

    if not matching_layers:
        raise ValueError(
            f"Layer '{layer_name}' was not found in map '{map_name}'.")

    if len(matching_layers) > 1:
        raise ValueError(
            f"More than one layer named '{layer_name}' was found in "
            f"map '{map_name}'. Use a unique layer name.")

    layer = matching_layers[0]

    if not layer.isFeatureLayer:
        raise TypeError(f"Layer '{layer_name}' is not a feature layer.")

    if REQUIRE_EXISTING_LAYER_SOURCE:
        layer_source = normalize_catalog_path(layer.dataSource)
        expected_source = normalize_catalog_path(enterprise_feature_class)

        if layer_source != expected_source:
            raise ValueError(
                f"Layer '{layer_name}' is not using the configured feature class. "
                f"Expected: {enterprise_feature_class}; actual: {layer.dataSource}")

    LOGGER.info(
        "Existing map '%s' and feature layer '%s' were found successfully.",
        map_name,
        layer_name)

    return map_object, layer


def normalize_catalog_path(path_value):
    """
    Normalize a catalog path for a case-insensitive Windows path comparison.
    """

    return os.path.normcase(os.path.normpath(str(path_value)))

# 4. PORTAL ITEM AND PROPERTY FUNCTIONS
ITEM_PROPERTY_NAMES = [
    "title",
    "snippet",
    "description",
    "tags",
    "accessInformation",
    "licenseInfo",
    "culture",
    "typeKeywords",
    "categories"]


def get_item_properties(item):
    """
    Capture user-managed Portal item properties before the overwrite.
    These properties are restored after publishing as an additional safeguard.
    """

    properties = {}

    for property_name in ITEM_PROPERTY_NAMES:
        value = getattr(item, property_name, None)

        if value is not None:
            properties[property_name] = deepcopy(value)

    return properties


def get_sharing_properties(item):
    """
    Capture the hosted feature layer's current sharing.

    Returns:
        Dictionary containing:
            - everyone: True if shared publicly
            - org: True if shared with the organization
            - group_ids: IDs of groups with which the item is shared
    """

    LOGGER.info("Capturing current sharing for item %s.",item.id)

    # item.sharing is a SharingManager property, not a function.
    sharing_manager = item.sharing

    # Obtain the current sharing level.
    sharing_level = str(sharing_manager.sharing_level).upper()

    # Obtain the groups with which the item is currently shared.
    shared_groups = sharing_manager.groups.list()

    group_ids = [
        group.id
        for group in shared_groups]

    sharing_properties = {
        "everyone": sharing_level == "EVERYONE",
        "org": sharing_level in ("ORGANIZATION", "EVERYONE"),
        "group_ids": group_ids}

    LOGGER.info(
        "Sharing captured for item %s: "
        "everyone=%s, organization=%s, groups=%s",
        item.id,
        sharing_properties["everyone"],
        sharing_properties["org"],
        sharing_properties["group_ids"])

    return sharing_properties


def restore_item_properties(item, properties):
    """Restore the item properties captured before the overwrite."""

    if not properties:
        return

    LOGGER.info("Restoring existing metadata and descriptive properties for item %s.",item.id)

    result = item.update(item_properties=properties)

    if result is not True:
        raise RuntimeError(f"Portal item properties could not be restored for {item.id}.")


def update_feature_service_thumbnail(item):
    """
    Update the existing ArcGIS Enterprise feature service item with the
    thumbnail stored in the 'thumbnail' folder beside this script.
    """

    thumbnail_path = (
        SCRIPT_DIRECTORY
        / "thumbnail"
        / "OpenData_Thumbnail.png")

    LOGGER.info("Updating thumbnail for feature service item %s.",item.id)

    if not thumbnail_path.exists():
        raise FileNotFoundError(f"Thumbnail file was not found: {thumbnail_path}")

    update_result = item.update(
        thumbnail=str(thumbnail_path))

    if update_result is not True:
        raise RuntimeError("The feature service thumbnail could not be updated. "
                          f"ArcGIS Enterprise returned: {update_result!r}")

    LOGGER.info("Feature service thumbnail updated successfully: %s",thumbnail_path)



def validate_portal_items(gis, service_config):
    """
    Retrieve and validate the hosted feature layer and Service Definition
    items using their item IDs.
    """

    hosted_feature_layer_item_id = service_config["hosted_feature_layer_item_id"]
    service_definition_item_id = service_config["service_definition_item_id"]

    LOGGER.info(
        "Retrieving the hosted feature layer by item ID: %s",
        hosted_feature_layer_item_id)

    feature_item = gis.content.get(hosted_feature_layer_item_id)

    if feature_item is None:
        raise ValueError("The hosted feature layer item ID was not found: "
                        f"{hosted_feature_layer_item_id}")

    LOGGER.info("Retrieving the Service Definition by item ID: %s",
        service_definition_item_id)

    sd_item = gis.content.get(service_definition_item_id)

    if sd_item is None:
        raise ValueError(
            "The Service Definition item ID was not found: "
            f"{service_definition_item_id}")

    valid_feature_types = {
        "Feature Service",
        "Feature Layer",
        "Feature Layer Collection"}

    if feature_item.type not in valid_feature_types:
        raise TypeError("hosted_feature_layer_item_id does not identify a hosted feature "
                       f"layer. Portal item type: {feature_item.type}")

    if sd_item.type != "Service Definition":
        raise TypeError(
            "service_definition_item_id does not identify a Service "
           f"Definition item. Portal item type: {sd_item.type}")

    if feature_item.owner != sd_item.owner:
        LOGGER.warning("The feature layer and Service Definition items have different"
            "owners. Feature layer owner: %s; SD owner: %s.",
            feature_item.owner,
            sd_item.owner)

    LOGGER.info("Portal item validation completed. Feature layer: '%s'; "
        "Service Definition: '%s'.",
        feature_item.title,
        sd_item.title)

    return feature_item, sd_item


# 5. SERVICE DEFINITION AND OVERWRITE FUNCTIONS
def create_service_definition(map_object, staging_directory, service_config, feature_item):
    """
    Create an SDDraft and staged SD file from the existing configured map.
    The project is not saved or deleted.
    """

    service_name = service_config["service_name"]

    LOGGER.info("Creating a temporary service definition from map '%s'.",map_object.name)

    sddraft_path = staging_directory / f"{service_name}.sddraft"
    sd_path = staging_directory / f"{service_name}.sd"

    sharing_draft = map_object.getWebLayerSharingDraft(
        "HOSTING_SERVER",
        "FEATURE",
        service_name)

    # This instructs ArcGIS to overwrite an existing service instead of
    # publishing a new hosted feature layer.
    sharing_draft.overwriteExistingService = True

    # Preserve the service's existing capabilities and ensure Sync is enabled.
    feature_layer_collection = FeatureLayerCollection.fromitem(feature_item)
    existing_capabilities = [
        capability.strip()
        for capability in feature_layer_collection.properties.capabilities.split(",")
        if capability.strip()]

    if "Sync" not in existing_capabilities:
        existing_capabilities.append("Sync")

    sharing_draft.featureCapabilities = ",".join(existing_capabilities)

    # Allow others to export the hosted feature layer to different formats.
    sharing_draft.allowExporting = True

    # Approve the hosted feature layer for public data collection.
    sharing_draft.approvePublicDataCollection = True
    
    # Preserve the existing server folder location.
    if PORTAL_FOLDER:
        sharing_draft.portalFolder = PORTAL_FOLDER

    LOGGER.info("Exporting Service Definition Draft: %s",sddraft_path)

    sharing_draft.exportToSDDraft(
        str(sddraft_path))

    LOGGER.info(
        "Staging Service Definition: %s",
        sd_path)

    arcpy.server.StageService(
        str(sddraft_path),
        str(sd_path))

    if not sd_path.exists():
        raise RuntimeError(f"The staged Service Definition was not created: {sd_path}")

    LOGGER.info("Temporary Service Definition created successfully.")

    return sd_path


def update_and_publish_service_definition(
    sd_item,
    feature_item,
    sd_path):
    """
       Upload the staged SD file to the existing Service Definition item and publish it as an overwrite.
       The expected hosted feature layer item ID is checked after publishing.
    """

    LOGGER.info("Updating existing Service Definition item %s.",sd_item.id)

    update_result = sd_item.update(
        data=str(sd_path))

    if update_result is not True:
        raise RuntimeError("The existing Service Definition item could not be updated.")

    LOGGER.info("Publishing Service Definition item as an overwrite.")

    published_item = sd_item.publish(
        overwrite=True)

    if published_item is None:
        raise RuntimeError("The Service Definition publish operation did not return a "
                           "hosted feature layer item.")

    if published_item.id != feature_item.id:
        raise RuntimeError(
            "The publish operation returned an unexpected hosted feature "
            "layer item ID. "
            f"Expected: {feature_item.id}; returned: {published_item.id}. "
            "Review the relationship between the Service Definition and "
            "hosted feature layer before running the script again.")

    LOGGER.info("Hosted feature layer %s was overwritten successfully.",published_item.id)

    return published_item

# 6. EMAIL FUNCTION
def send_status_email(success, error_message=None):
    """Send an email containing the script status and attach the log file."""

    status = "SUCCESS" if success else "FAILED"

    message = EmailMessage()
    message["From"] = EMAIL_FROM
    message["To"] = ", ".join(EMAIL_TO)
    message["Subject"] = (
        f"OpenData Update Script - {status} - "
        f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}")

    body_lines = [
        "OpenData hosted feature layer update result",
        "",
        f"Status: {status}",
        f"Run date: {datetime.datetime.now():%Y-%m-%d %H:%M:%S}",
        f"ArcGIS Enterprise: {ENTERPRISE_URL}",
        f"ArcGIS Pro project: {APRX_PATH}",
        f"Configured services: {len(SERVICE_CONFIGS)}",
        f"Log file: {LOG_FILE}"]

    for service_config in SERVICE_CONFIGS:
        body_lines.extend([
            "",
            f"Service: {service_config['service_name']}",
            f"Hosted feature layer item ID: "
            f"{service_config['hosted_feature_layer_item_id']}",
            f"Service Definition item ID: "
            f"{service_config['service_definition_item_id']}",
            f"Map: {service_config['map_name']}",
            f"Layer: {service_config['layer_name']}",
            f"Feature class: {service_config['enterprise_feature_class']}"])

    if error_message:
        body_lines.extend([
            "",
            "Error:",
            error_message])

    message.set_content("\n".join(body_lines))

    if LOG_FILE.exists():
        with LOG_FILE.open("rb") as log_handle:
            message.add_attachment(
                log_handle.read(),
                maintype="text",
                subtype="plain",
                filename=LOG_FILE.name)

    LOGGER.info("Sending status email through %s:%s.",SMTP_SERVER,SMTP_PORT)

    with smtplib.SMTP(
        SMTP_SERVER,
        SMTP_PORT,
        timeout=60
    ) as smtp_connection:

        smtp_connection.send_message(message)

    LOGGER.info("Status email sent successfully.")

# 7. MAIN SCRIPT
def main():
    """Run the complete hosted feature layer updates."""

    success = False
    error_message = None
    staging_directory = None

    project = None
    map_object = None
    layer = None
    gis = None
    feature_item = None
    sd_item = None

    try:
        LOGGER.info("=" * 75)
        LOGGER.info("OpenData Update Script started.")
        LOGGER.info("Script location: %s", SCRIPT_PATH)
        LOGGER.info("Log file: %s", LOG_FILE)
        LOGGER.info("=" * 75)

        arcpy.env.overwriteOutput = True

        # Step 1: Validate local configuration and data access.
        validate_configuration()

        # Step 2: Sign in to ArcGIS Enterprise using the data owner account.
        LOGGER.info("Signing in to ArcGIS Enterprise with ArcPy.")

        arcpy.SignInToPortal(
            ENTERPRISE_URL,
            PORTAL_USERNAME,
            PORTAL_PASSWORD)

        LOGGER.info("Connecting to ArcGIS Enterprise with the ArcGIS API for Python.")

        gis = GIS(
            ENTERPRISE_URL,
            PORTAL_USERNAME,
            PORTAL_PASSWORD)

        LOGGER.info("Connected to ArcGIS Enterprise as '%s'.",gis.users.me.username)

        # Step 3: Open the existing ArcGIS Pro project once.
        LOGGER.info("Opening existing ArcGIS Pro project: %s", APRX_PATH)
        project = arcpy.mp.ArcGISProject(str(APRX_PATH))

        # Step 4: Update each configured hosted feature service.
        for service_number, service_config in enumerate(SERVICE_CONFIGS, start=1):
            service_name = service_config["service_name"]

            LOGGER.info("-" * 75)
            LOGGER.info(
                "Processing service %s of %s: %s",
                service_number,
                len(SERVICE_CONFIGS),
                service_name)

            # Retrieve Portal items by their item IDs.
            feature_item, sd_item = validate_portal_items(
                gis,
                service_config)

            # Preserve the Portal item properties before overwriting.
            feature_properties = get_item_properties(feature_item)
            sd_properties = get_item_properties(sd_item)

            # Preserve the hosted feature layer's sharing.
            saved_sharing = get_sharing_properties(feature_item)

            # Find the configured map and layer.
            map_object, layer = get_project_map_and_layer(
                project,
                service_config)

            # Create a separate temporary staging folder for this service.
            staging_directory = Path(
                tempfile.mkdtemp(
                    prefix=f"OpenData_Update_{service_name}_"))

            LOGGER.info(
                "Temporary publishing directory: %s",
                staging_directory)

            try:
                # Build a temporary SD from the configured map.
                sd_path = create_service_definition(
                    map_object,
                    staging_directory,
                    service_config,
                    feature_item)

                # Update the existing SD item and overwrite the hosted layer.
                published_item = update_and_publish_service_definition(
                    sd_item,
                    feature_item,
                    sd_path)

                # Refresh item objects after the overwrite.
                feature_item = gis.content.get(published_item.id)
                sd_item = gis.content.get(sd_item.id)

                # Restore item properties as an additional safeguard.
                restore_item_properties(
                    feature_item,
                    feature_properties)

                restore_item_properties(
                    sd_item,
                    sd_properties)

                # Apply the saved thumbnail to the existing hosted feature service.
                update_feature_service_thumbnail(feature_item)

                LOGGER.info(
                    "Service '%s' completed successfully.",
                    service_name)

            finally:
                layer = None
                map_object = None

                if staging_directory and staging_directory.exists():
                    try:
                        shutil.rmtree(staging_directory)
                        LOGGER.info("Temporary publishing files were removed.")
                    except Exception:
                        LOGGER.warning(
                            "Temporary publishing directory could not be removed: %s",
                            staging_directory,
                            exc_info=True)

                staging_directory = None

        success = True

        # Include ArcPy geoprocessing messages when available.
        try:
            arcpy_messages = arcpy.GetMessages()

            if arcpy_messages:
                LOGGER.info("ArcPy messages:\n%s",arcpy_messages)
        except Exception:
            pass

    finally:
        # Delete Python references without saving the ArcGIS Pro project.
        layer = None
        map_object = None
        project = None

        # Remove temporary SD and SDDraft files if an unexpected error occurred.
        if staging_directory and staging_directory.exists():
            try:
                shutil.rmtree(staging_directory)

                LOGGER.info("Temporary publishing files were removed.")
            except Exception:
                LOGGER.warning(
                    "Temporary publishing directory could not be removed: %s",
                    staging_directory,
                    exc_info=True)

        # Flush the log before attaching it to the email.
        for handler in LOGGER.handlers:
            handler.flush()

        try:
            send_status_email(
                success=success,
                error_message=error_message)
        except Exception:
            LOGGER.exception("The status email could not be sent.")

        for handler in LOGGER.handlers:
            handler.flush()

    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
