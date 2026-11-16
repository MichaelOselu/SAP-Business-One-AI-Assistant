"""Report catalog. Importing this package registers every report."""
from app.reports import banking, controls, crm, custom, executive, finance, inventory, management, opsplus, profit, purchasing, sales  # noqa: F401
from app.reports.engine import CATEGORIES, REPORTS, ReportError, catalog, run  # noqa: F401
