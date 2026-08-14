import os
from dotenv import load_dotenv

load_dotenv()

# ---- Browser ----
HEADLESS = os.getenv("HEADLESS", "true").lower() == "true"
DOWNLOAD_DIR = os.getenv("DOWNLOAD_DIR", os.path.abspath("downloads"))

# ---- CRM ----
CRM_PROVIDER = os.getenv("CRM_PROVIDER", "hubspot")  # hubspot | pipedrive | zoho | salesforce
HUBSPOT_API_KEY = os.getenv("HUBSPOT_API_KEY", "")
PIPEDRIVE_API_TOKEN = os.getenv("PIPEDRIVE_API_TOKEN", "")
PIPEDRIVE_DOMAIN = os.getenv("PIPEDRIVE_DOMAIN", "")  # e.g. yourcompany.pipedrive.com
ZOHO_ACCESS_TOKEN = os.getenv("ZOHO_ACCESS_TOKEN", "")
ZOHO_API_DOMAIN = os.getenv("ZOHO_API_DOMAIN", "https://www.zohoapis.com")
SALESFORCE_INSTANCE_URL = os.getenv("SALESFORCE_INSTANCE_URL", "")
SALESFORCE_ACCESS_TOKEN = os.getenv("SALESFORCE_ACCESS_TOKEN", "")

# ---- Email ----
IMAP_HOST = os.getenv("IMAP_HOST", "imap.gmail.com")
IMAP_PORT = int(os.getenv("IMAP_PORT", "993"))
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
EMAIL_ADDRESS = os.getenv("EMAIL_ADDRESS", "")
EMAIL_PASSWORD = os.getenv("EMAIL_PASSWORD", "")  # use an app password
ATTACHMENT_DIR = os.getenv("ATTACHMENT_DIR", os.path.abspath("attachments"))

# ---- Lead sources ----
FREELANCER_OAUTH_TOKEN = os.getenv("FREELANCER_OAUTH_TOKEN", "")
UPWORK_ACCESS_TOKEN = os.getenv("UPWORK_ACCESS_TOKEN", "")
GOOGLE_SEARCH_API_KEY = os.getenv("GOOGLE_SEARCH_API_KEY", "")
GOOGLE_SEARCH_CX = os.getenv("GOOGLE_SEARCH_CX", "")
FIVERR_CSV_PATH = os.getenv("FIVERR_CSV_PATH", "fiverr_leads.csv")

# ---- Calendar (Google) ----
GOOGLE_CREDENTIALS_FILE = os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
GOOGLE_TOKEN_FILE = os.getenv("GOOGLE_TOKEN_FILE", "token.json")
GOOGLE_CALENDAR_ID = os.getenv("GOOGLE_CALENDAR_ID", "primary")
