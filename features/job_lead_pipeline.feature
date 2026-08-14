Feature: Job lead generation pipeline
  As a sales team
  I want to scrape job listings and collect HR contacts
  So that leads are automatically created in the CRM and outreach emails sent

  Scenario: Scrape job board and create CRM leads
    Given the browser agent is started
    When I scrape job listings from the demo job board
    Then job listings should be collected
    And each listing should be created as a lead in the CRM

  Scenario: Auto-reply to inbound sales inquiries and schedule a call
    Given the email agent is connected to the inbox
    When I read unseen emails and classify them
    Then emails classified as "sales_inquiry" should get an auto-reply
    And a follow-up meeting should be scheduled on the calendar
