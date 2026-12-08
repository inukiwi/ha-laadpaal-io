"""Constants for the Laadpaal.io integration."""

DOMAIN = "laadpaal_io"

# Legacy key retained on automatically migrated entries for unique ID compatibility.
CONF_LOCATION_ID = "location_id"

# DOT-NL entry data keys.
CONF_FEATURE_ID = "feature_id"
CONF_ADDRESS = "address"
CONF_CPO_ID = "cpo_id"
CONF_MANUFACTURER = "manufacturer"

# Search radius in meters
SEARCH_RADIUS_METERS = 100.0
POLL_RADIUS_METERS = 10.0
MIGRATION_RADIUS_METERS = 2.0

# Repair issue ID prefix
MIGRATION_ISSUE_PREFIX = "migration_reconfigure"

# Optional per charge point status from the nationwide NDW OCPI export
CONF_CHARGEPOINT_STATUS = "chargepoint_status"
OCPI_LOCATIONS_URL = "https://opendata.ndw.nu/charging_point_locations_ocpi.json.gz"
# The export is only downloaded when the aggregated availability of a tracked
# station changes in a way that cannot be resolved without it, plus a fallback.
OCPI_FALLBACK_INTERVAL_SECONDS = 6 * 3600
# Retry once when a fresh export does not match the DOT-NL counts yet.
OCPI_MISMATCH_RETRY_SECONDS = 120
OCPI_MAX_MISMATCH_RETRIES = 2
EVENT_OCPI_UPDATE = "laadpaal_io_ocpi_update"
