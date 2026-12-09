import argparse
import sys

sys.path.append(".")
from parsers.process_article import process_article
import json
import os
import logging

parser = argparse.ArgumentParser()
parser.add_argument(
    "-c", "--content_path", type=str, required=True, help="Path to contents file"
)
parser.add_argument(
    "-u", "--url", type=str, required=True, help="URL contents came from"
)
parser.add_argument(
    "-s",
    "--site_name",
    type=str,
    required=True,
    help="Site name as listed in target_sites.json",
)
parser.add_argument(
    "-m", "--meta_path", type=str, required=True, help="Path to metadata file"
)
args = parser.parse_args()

logging.basicConfig(level=logging.INFO)

with open(args.content_path) as content_file:
    content = content_file.read()
    content_file.close()

with open(args.meta_path) as meta_file:
    meta_json = json.loads(meta_file.read())
    meta_file.close()

res = process_article(content, args.url, args.site_name, meta_json, True, "master")
print(res)
print('Completed.')