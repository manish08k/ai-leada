"""
Browser Agent
Login, fill forms, download files, upload documents, click, scrape data,
handle pagination, read dashboards. Built on Selenium.
"""
import os
import time
import logging
from typing import List, Dict, Optional

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException, NoSuchElementException, ElementClickInterceptedException
)
from webdriver_manager.chrome import ChromeDriverManager

from config import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("BrowserAgent")


class BrowserAgent:
    def __init__(self, headless: bool = None, download_dir: str = None):
        self.headless = settings.HEADLESS if headless is None else headless
        self.download_dir = download_dir or settings.DOWNLOAD_DIR
        os.makedirs(self.download_dir, exist_ok=True)
        self.driver = self._build_driver()
        self.wait = WebDriverWait(self.driver, 20)

    def _build_driver(self):
        options = Options()
        if self.headless:
            options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--window-size=1920,1080")
        prefs = {
            "download.default_directory": self.download_dir,
            "download.prompt_for_download": False,
            "plugins.always_open_pdf_externally": True,
        }
        options.add_experimental_option("prefs", prefs)
        service = Service(ChromeDriverManager().install())
        return webdriver.Chrome(service=service, options=options)

    # ---------------- Navigation ----------------
    def open(self, url: str):
        logger.info(f"Navigating to {url}")
        self.driver.get(url)
        return self

    # ---------------- Login ----------------
    def login(self, url: str, username: str, password: str,
              username_selector: str, password_selector: str,
              submit_selector: str, by: By = By.CSS_SELECTOR):
        self.open(url)
        self.wait.until(EC.presence_of_element_located((by, username_selector)))
        self.driver.find_element(by, username_selector).send_keys(username)
        self.driver.find_element(by, password_selector).send_keys(password)
        self.driver.find_element(by, submit_selector).click()
        logger.info("Login submitted")
        return self

    # ---------------- Forms ----------------
    def fill_form(self, fields: Dict[str, str], by: By = By.CSS_SELECTOR):
        """fields = {selector: value}"""
        for selector, value in fields.items():
            el = self.wait.until(EC.presence_of_element_located((by, selector)))
            tag = el.tag_name.lower()
            if tag == "select":
                Select(el).select_by_visible_text(value)
            else:
                el.clear()
                el.send_keys(value)
        return self

    def click(self, selector: str, by: By = By.CSS_SELECTOR, retries: int = 3):
        for attempt in range(retries):
            try:
                el = self.wait.until(EC.element_to_be_clickable((by, selector)))
                el.click()
                return self
            except ElementClickInterceptedException:
                time.sleep(1)
        raise ElementClickInterceptedException(f"Could not click {selector}")

    # ---------------- Uploads / Downloads ----------------
    def upload_document(self, selector: str, file_path: str, by: By = By.CSS_SELECTOR):
        el = self.wait.until(EC.presence_of_element_located((by, selector)))
        el.send_keys(os.path.abspath(file_path))
        logger.info(f"Uploaded {file_path}")
        return self

    def download_file(self, link_selector: str, timeout: int = 30, by: By = By.CSS_SELECTOR):
        before = set(os.listdir(self.download_dir))
        self.click(link_selector, by=by)
        end = time.time() + timeout
        while time.time() < end:
            after = set(os.listdir(self.download_dir))
            new_files = [f for f in (after - before) if not f.endswith(".crdownload")]
            if new_files:
                return os.path.join(self.download_dir, new_files[0])
            time.sleep(1)
        raise TimeoutException("Download did not complete in time")

    # ---------------- Scraping ----------------
    def scrape_text(self, selector: str, by: By = By.CSS_SELECTOR) -> List[str]:
        elements = self.driver.find_elements(by, selector)
        return [e.text.strip() for e in elements if e.text.strip()]

    def scrape_table(self, table_selector: str, by: By = By.CSS_SELECTOR) -> List[List[str]]:
        table = self.wait.until(EC.presence_of_element_located((by, table_selector)))
        rows = table.find_elements(By.TAG_NAME, "tr")
        data = []
        for row in rows:
            cells = row.find_elements(By.TAG_NAME, "td") or row.find_elements(By.TAG_NAME, "th")
            data.append([c.text.strip() for c in cells])
        return data

    def scrape_attribute(self, selector: str, attribute: str, by: By = By.CSS_SELECTOR) -> List[str]:
        elements = self.driver.find_elements(by, selector)
        return [e.get_attribute(attribute) for e in elements]

    # ---------------- Pagination ----------------
    def paginate_and_collect(self, item_selector: str, next_button_selector: str,
                              max_pages: int = 10, by: By = By.CSS_SELECTOR) -> List[str]:
        collected = []
        for page in range(max_pages):
            collected.extend(self.scrape_text(item_selector, by=by))
            try:
                next_btn = self.driver.find_element(by, next_button_selector)
                if not next_btn.is_enabled():
                    break
                next_btn.click()
                self.wait.until(EC.staleness_of(next_btn))
            except NoSuchElementException:
                break
        return collected

    # ---------------- Dashboards ----------------
    def read_dashboard(self, metric_selectors: Dict[str, str], by: By = By.CSS_SELECTOR) -> Dict[str, str]:
        """metric_selectors = {metric_name: selector}"""
        result = {}
        for name, selector in metric_selectors.items():
            try:
                el = self.wait.until(EC.presence_of_element_located((by, selector)))
                result[name] = el.text.strip()
            except TimeoutException:
                result[name] = None
        return result

    # ---------------- Example: job search + collect emails (search-based sites) ----------------
    def search_jobs_collect_hr_emails(self, site_url: str, query: str,
                                       search_box_selector: str, search_button_selector: str,
                                       job_card_selector: str, email_regex_selector: str = None) -> List[Dict]:
        """For sites with a live search box (e.g. an internal ATS or job board you control).
        Public boards like Indeed/LinkedIn actively block automated scraping (bot detection,
        CAPTCHAs, IP bans) so selectors there break often and this is not a reliable target."""
        import re
        self.open(site_url)
        self.fill_form({search_box_selector: query})
        self.click(search_button_selector)
        job_cards = self.driver.find_elements(By.CSS_SELECTOR, job_card_selector)
        results = []
        email_pattern = re.compile(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+")
        for card in job_cards:
            text = card.text
            emails = email_pattern.findall(text)
            results.append({
                "title": text.split("\n")[0] if text else None,
                "hr_emails": emails,
            })
        return results

    # ---------------- Static listing scrape (no search box needed) ----------------
    def scrape_static_job_listings(self, site_url: str, container_selector: str,
                                    title_selector: str, company_selector: str,
                                    location_selector: str = None,
                                    link_selector: str = "a",
                                    by: By = By.CSS_SELECTOR) -> List[Dict]:
        """Scrapes every job card on a static listing page (no search interaction required).
        Works reliably against realpython.github.io/fake-jobs, a static site built
        specifically for scraping practice with no anti-bot measures."""
        self.open(site_url)
        self.wait.until(EC.presence_of_element_located((by, container_selector)))
        container = self.driver.find_element(by, container_selector)
        cards = container.find_elements(By.CSS_SELECTOR, ".card")
        results = []
        for card in cards:
            try:
                title = card.find_element(By.CSS_SELECTOR, title_selector).text.strip()
            except NoSuchElementException:
                title = None
            try:
                company = card.find_element(By.CSS_SELECTOR, company_selector).text.strip()
            except NoSuchElementException:
                company = None
            location = None
            if location_selector:
                try:
                    location = card.find_element(By.CSS_SELECTOR, location_selector).text.strip()
                except NoSuchElementException:
                    pass
            try:
                links = card.find_elements(By.CSS_SELECTOR, link_selector)
                apply_link = links[-1].get_attribute("href") if links else None
            except NoSuchElementException:
                apply_link = None
            results.append({
                "title": title, "company": company,
                "location": location, "apply_link": apply_link,
            })
        return results

    def quit(self):
        self.driver.quit()
        logger.info("Browser closed")


if __name__ == "__main__":
    agent = BrowserAgent(headless=True)
    try:
        agent.open("https://example.com")
        print(agent.scrape_text("h1"))
    finally:
        agent.quit()
