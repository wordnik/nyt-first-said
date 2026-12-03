# -*- coding: utf-8 -*-
#!/usr/bin/python
import sys
import string
import time
import os
import json
import argparse
import boto3
import urllib.request as urllib2
import logging

from utils.summary import add_summary_line
from utils.headless import HeadlessBrowser
from utils.errors import ConfigError
from parsers.utils import grab_url, get_feed_urls
from parsers.parse_fns import parse_fns
from parsers.archive_bounce import download_via_archive
from parsers.process_article import process_article

articles_processed = 0
new_words_found = 0
dynamo = boto3.client("dynamodb")
browser = HeadlessBrowser()
run_count = 0
strategies_unused = [
        { "parser_name": "article_based", "parser_params": {} },
        { "parser_name": "custom_parent", "parser_params": { "parent_selector": "main" } },
        { "parser_name": "browser_article_based", "parser_params": {} },
        ]

argparser = argparse.ArgumentParser()
argparser.add_argument('site_name')
argparser.add_argument('--branch')
argparser.add_argument('--revisit')
args = argparser.parse_args()

# Open the site configs.
target_sites_text = open("data/target_sites.json", "r").read()
target_sites = json.loads(target_sites_text)
site = target_sites.get(args.site_name)
branch = "master"
if args.branch:
    branch = args.branch

if not site:
    print("Could not find site config for " + args.site_name)
    quit()

# Assuming we're running from the project root.

def report_disallowed_redirect(site_name, parser_name, e):
    logging.info(f"Disallowed redirect: {e.reason}")
    dynamo.put_item(
        TableName="nyt-said-site-results",
        Item={
            "site": {"S": site_name},
            "articles_processed": {"N": str(articles_processed)},
            "succeeding_parser_name": {"S": parser_name},
            "disallowed_redirect_happened": {"BOOL": True}
        })

def humanize_url(article):
    return article.split("/")[-1].split(".html")[0].replace("-", " ")


def process_links(links, parser_name, parser_params):
    global articles_processed
    for link in links:
        link = link.replace("http://", "https://")

        if link.find(":") == -1:
            # No protocol. Assume https.
            link = "https://" + link

        if not link.startswith("https://"):
            # Avoid mailto:, tel:, ftp:, etc.
            continue

        if link.find("/search") != -1:
            # Probably a search page without article-style content.
            continue

        # unseen article
        pause_secs = site.get("article_pause_secs", 5)
        if pause_secs == None:
            pause_secs = 0
        time.sleep(pause_secs)
        print("Getting Article {}".format(link))

        if parser_name.startswith("browser_") or parser_name.startswith("nyt_browser"):
            process_with_browser(url=link, site=site, parser_name=parser_name, parser_params=parser_params)
        else:
            process_with_request(link=link, site=site, parser_name=parser_name, parser_params=parser_params)

def process_with_request(link, site, parser_name, parser_params):
    global articles_processed, new_words_found
    content_url = link

    html = ""
    try:
        html = grab_url(content_url)
    except urllib2.HTTPError as e:
        if e.code == 404:
            self.real_article = False
            return 
        if e.code == 302:
            report_disallowed_redirect(site["site"], parser_name, e)
            return

        raise
    print("got html")

    parse = parse_fns.get(parser_name, parse_fns["article_based"])
    if not parser_params:
        parser_params = {}
    parser_params.update({ "html": html })
    parsed = parse(**parser_params)

    if parsed:
        body = parsed.get("body", "")
        if len(body) > 0:
            res = process_article(body, link,
                site.get('site', '[unnamed]'), parsed.get("meta", {}),
                args.revisit, branch)
            articles_processed += res.get('articles_processed', 0)
            new_words_found += res.get('new_words_found', 0)
        else:
            logging.info(f"No body obtained via {parser_name} from {content_url}.")

def process_with_browser(url, site, parser_name, parser_params):
    global articles_processed, new_words_found

    parse = parse_fns.get(parser_name)
    site_name = site.get('site', '[unnamed]')
    if not parse:
        raise ConfigError(f"site {site_name} config's {site['parser_name']} can't be found.")

    parsed = parse(browser, url)
    # print("parsed!")
    # print(parsed)
    body = parsed.get("body")
    if body and len(body) > 0:
        res = process_article(body, url, site_name,
            parsed.get("meta", {}), args.revisit, branch)
        articles_processed += res.get('articles_processed', 0)
        new_words_found += res.get('new_words_found', 0)
    else:
        logging.info(f"No body obtained via {parser_name} from {url}.")
        report_failure = parsed.get("report_failure_fn", None)
        if report_failure:
            report_failure(browser=browser, url=url)

def run_brush(parser_name, parser_params):
    global run_count

    start_time = time.time()

    print(f"Started simple_scrape run {run_count}.")

    feed_requester = grab_url
    if parser_name.startswith("browser_"):
        feed_requester = browser.get_content
    
    domain = ""
    domains = site["domains"]
    if len(domains) > 0:
        domain = domains[0]
    else:
        domain = site["feeder_pages"][0].replace("https://", "")

    try:
        links = get_feed_urls(site["feeder_pages"], domain, feed_requester)
    except urllib2.HTTPError as e:
        if e.code == 302:
            report_disallowed_redirect(site["site"], parser_name, e)
            return

    if len(links) < 1:
        add_summary_line("Could not get any top-level links with " + parser_name + ".")
        # If the site has been able to get results before, assume this is a
        # passing issue.
        if not site["works"]:
            # TODO: Look into making this part of the target site definition.
            if feed_requester == browser.get_content:
                parse_fns["browser_report_failure"](browser, domain + "_links")
    else:
        process_links(links, parser_name, parser_params)

    elapsed_time = time.time() - start_time
    add_summary_line(f"Time Elapsed for run {run_count} (seconds): {elapsed_time}")
    add_summary_line(f"Articles processed for run {run_count}: {articles_processed}, new words found: {new_words_found}")
    run_count += 1

    site_name = site.get("site", "[unnamed]")

    if site.get("works", False) == False:
        # Report how it went.
        res = dynamo.put_item(
                TableName="nyt-said-site-results",
                Item={
                    "site": {"S": site_name},
                    "articles_processed": {"N": str(articles_processed)},
                    "succeeding_parser_name": {"S": parser_name}
                })

        if articles_processed < 1 and len(strategies_unused) > 0:
            # Try again if we didn't get anything.
            strategy = strategies_unused.pop()
            run_brush(**strategy)

if __name__ == '__main__':
    run_brush(site.get("parser_name"), site.get("parser_params"))

browser.close()
