"""
Email Agent
Read inbox, classify emails, reply, draft personalized emails,
follow up automatically, extract attachments.
"""
import os
import re
import imaplib
import smtplib
import email
import logging
from email.header import decode_header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import List, Dict, Optional

from config import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("EmailAgent")

CLASSIFICATION_RULES = {
    "spam": ["unsubscribe", "winner", "free money", "click here now"],
    "sales_inquiry": ["pricing", "quote", "interested in", "demo"],
    "support": ["issue", "not working", "bug", "help me", "problem"],
    "follow_up_needed": ["following up", "checking in", "any update"],
}


class EmailAgent:
    def __init__(self, address: str = None, password: str = None):
        self.address = address or settings.EMAIL_ADDRESS
        self.password = password or settings.EMAIL_PASSWORD
        self.dry_run = not (self.address and self.password)
        os.makedirs(settings.ATTACHMENT_DIR, exist_ok=True)

    # ---------------- Inbox ----------------
    def _connect_imap(self):
        imap = imaplib.IMAP4_SSL(settings.IMAP_HOST, settings.IMAP_PORT)
        imap.login(self.address, self.password)
        return imap

    def read_inbox(self, folder: str = "INBOX", limit: int = 20, unseen_only: bool = True) -> List[Dict]:
        if self.dry_run:
            logger.info("[DRY RUN] No email credentials configured — skipping inbox read.")
            return []
        imap = self._connect_imap()
        imap.select(folder)
        criterion = "UNSEEN" if unseen_only else "ALL"
        status, data = imap.search(None, criterion)
        if status != "OK" or not data or not data[0]:
            imap.logout()
            return []
        ids = data[0].split()[-limit:]
        messages = []
        for msg_id in reversed(ids):
            fstatus, msg_data = imap.fetch(msg_id, "(RFC822)")
            if fstatus != "OK" or not msg_data or not isinstance(msg_data[0], tuple) or len(msg_data[0]) < 2:
                logger.warning(f"Could not fetch message {msg_id}, skipping")
                continue
            raw = msg_data[0][1]
            msg = email.message_from_bytes(raw)
            subject = self._decode(msg.get("Subject", ""))
            sender = self._decode(msg.get("From", ""))
            body = self._get_body(msg)
            messages.append({
                "id": msg_id.decode(), "subject": subject, "from": sender,
                "body": body, "raw_message": msg,
            })
        imap.logout()
        return messages

    def _decode(self, value: str) -> str:
        parts = decode_header(value)
        return "".join(
            p.decode(enc or "utf-8", errors="ignore") if isinstance(p, bytes) else p
            for p, enc in parts
        )

    def _get_body(self, msg) -> str:
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                disp = str(part.get("Content-Disposition"))
                if ctype == "text/plain" and "attachment" not in disp:
                    return part.get_payload(decode=True).decode(errors="ignore")
            return ""
        return msg.get_payload(decode=True).decode(errors="ignore")

    # ---------------- Classification ----------------
    def classify_email(self, subject: str, body: str) -> str:
        text = f"{subject} {body}".lower()
        for label, keywords in CLASSIFICATION_RULES.items():
            if any(kw in text for kw in keywords):
                return label
        return "general"

    # ---------------- Sending ----------------
    def _connect_smtp(self):
        smtp = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT)
        smtp.starttls()
        smtp.login(self.address, self.password)
        return smtp

    def send_email(self, to: str, subject: str, body: str, html: bool = False):
        if self.dry_run:
            logger.info(f"[DRY RUN] Would send email to {to} | subject: {subject}")
            logger.info(f"[DRY RUN] Body:\n{body}")
            return
        msg = MIMEMultipart()
        msg["From"] = self.address
        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "html" if html else "plain"))
        smtp = self._connect_smtp()
        smtp.sendmail(self.address, to, msg.as_string())
        smtp.quit()
        logger.info(f"Email sent to {to}")

    def reply(self, original_msg: Dict, body: str):
        subject = original_msg["subject"]
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"
        to_addr = re.search(r"<(.+?)>", original_msg["from"])
        to_addr = to_addr.group(1) if to_addr else original_msg["from"]
        self.send_email(to_addr, subject, body)

    def draft_personalized_email(self, name: str, context: str, template: str = None) -> str:
        template = template or (
            "Hi {name},\n\n{context}\n\n"
            "Let me know if you have any questions.\n\nBest regards,\nSales Team"
        )
        return template.format(name=name, context=context)

    def follow_up(self, to: str, name: str, topic: str, days_since: int = 3):
        body = self.draft_personalized_email(
            name,
            f"Just checking in about {topic}, it's been {days_since} days since we last spoke. "
            "Would love to hear your thoughts."
        )
        self.send_email(to, f"Following up: {topic}", body)

    # ---------------- Attachments ----------------
    def extract_attachments(self, msg: email.message.Message) -> List[str]:
        saved = []
        for part in msg.walk():
            disp = str(part.get("Content-Disposition"))
            if "attachment" in disp:
                filename = part.get_filename()
                if filename:
                    filename = self._decode(filename)
                    path = os.path.join(settings.ATTACHMENT_DIR, filename)
                    with open(path, "wb") as f:
                        f.write(part.get_payload(decode=True))
                    saved.append(path)
        return saved

    # ---------------- Batch processing ----------------
    def process_inbox_and_auto_reply(self, reply_map: Dict[str, str], limit: int = 20):
        """reply_map = {classification_label: reply_body}"""
        messages = self.read_inbox(limit=limit)
        results = []
        for m in messages:
            label = self.classify_email(m["subject"], m["body"])
            attachments = self.extract_attachments(m["raw_message"])
            if label in reply_map:
                self.reply(m, reply_map[label])
            results.append({"subject": m["subject"], "from": m["from"],
                             "label": label, "attachments": attachments})
        return results
