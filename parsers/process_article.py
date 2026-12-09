import logging
from parsers.utils import fill_out_sentence_object, split_words_by_unicode_punctuation
from utils.text_cleaning import (
    remove_punctuation,
    remove_trouble_characters,
    has_username,
    prepare_text_for_textblob,
)
from utils.bloom_filter import BloomFilter
import redis
from utils.word_count_cache import WordCountCache
from utils.uninteresting_words import (
    get_uninteresting_count_for_word,
    increment_uninteresting_count_for_word,
)
import time
from parsers.api_check import does_example_exist
import json
from utils.summary import add_summary_line
import boto3
from utils.url_visits import log_url_visit, was_url_visited
from textblob import TextBlob
from utils.sentence_filters import (
    has_balanced_punctuation,
    contains_line_breaks,
    has_bad_char,
)
from utils.language import is_english
from datetime import date
import random

today = date.today()
date_str = today.isoformat()

enable_redis = False

if enable_redis:
    cache = redis.StrictRedis(host="localhost", port=6379, db=0)
else:
    cache = WordCountCache()

bloom_filter = BloomFilter(size=26576494, num_hashes=10)
bloom_filter.load("data/bloom_filter.bits")

s3 = boto3.client("s3")


def ok_word(s):
    if s.endswith(".") or s.endswith("’"):  # trim trailing .
        s = s[:-1]

    if not s.islower():
        return False

    if has_bad_char(s):
        return False

    return not any(i.isdigit() or i in "(.@/#-_[" for i in s)


def post(
    word, article_url, sentence, meta, date, site, branch, bucket="nyt-said-sentences"
):
    new_words_found = 0
    try:
        sentence_obj = fill_out_sentence_object(
            word=word,
            sentence=sentence,
            article_url=article_url,
            date=date,
            meta=meta,
            api=site,
        )
        try:
            sentence_json = json.dumps(sentence_obj, indent=2)
        except Exception as error:
            print('JSON error %s' % error)
            return new_words_found

        if bucket == "nyt-said-sentences":
            add_summary_line(
                f"New word: {sentence_obj['word']}. Example: {sentence_obj['text']}"
            )
        else:
            logging.info(
                f"Uninteresting: {sentence_obj['word']}. Example: {sentence_obj['text']}"
            )
        obj_path = branch + "/" + word + ".json"
        s3.put_object(
            Bucket=bucket,
            Key=obj_path,
            Body=sentence_json.encode(),
            ContentType="application/json",
        )
        new_words_found += 1
    except UnicodeDecodeError as e:
        print(e)
    return new_words_found

# Returns whether or not this example exists (as a 0 or 1). Even if the method
# ends up posting the word, it may not make it all the way through the example
# pipeline, so we return False in that case.
def check_and_post_word(word, article_url, sentence, meta, date, site, branch):
    time.sleep(1)
    print("API Checking Word: {}".format(word))
    new_words_found = 0

    example_exists = does_example_exist(word)
    if example_exists:
        print("We already have an example for {}".format(word))
        return {
            'example_exists': example_exists, 'new_words_found': new_words_found
        }

    new_words_found = post(word, article_url, sentence, meta, date, site, branch)

    return {
      'example_exists': example_exists, 'new_words_found': new_words_found
    }


def process_article(content, url, site_name, meta, revisit, branch):
    articles_processed = 0
    new_words_found = 0

    if not revisit and was_url_visited(url):
        logging.info(
            f"Skipping article at {url} because we've already visited it before."
        )
        return {'articles_processed': 0, 'new_words_found': 0}

    uninteresting_sentence_params = []
    print("Processing Article")
    text = prepare_text_for_textblob(str(content))
    sentence_blob = TextBlob(text)
    for sentence in sentence_blob.sentences:
        sent_str = str(sentence)
        trunc_sent = sent_str[0:60] + '...'
        if len(sentence.tokens) > 200:
            logging.info(f"Skipping overly long sentence: {trunc_sent}")
            continue

        if contains_line_breaks(sent_str):
            logging.info(f"Skipping sentence with linebreaks: {trunc_sent}")
            continue

        if has_bad_char(sent_str):
            logging.info(f"Skipping sentence with bad char: {trunc_sent}")
            continue

        if has_username(sent_str):
            # If the sentence has "@word" tokens, they will parse as separate
            # "@" and "word" tokens, so we'll avoid this situation.
            continue

        if not has_balanced_punctuation(sent_str):
            continue

        if not is_english(sent_str):
            logging.info(f"Rejecting non-English string {trunc_sent}.")
            continue

        for token in sentence.tokens:
            # TODO: New inner loop with word split among tokens.
            words = split_words_by_unicode_punctuation(
                remove_trouble_characters(remove_punctuation(token.string))
            )
            for word in words:
                if len(word) < 2:
                    continue
                if bloom_filter.contains(word):
                    # print("Word is in Bloom filter: {}.".format(word))
                    if len(uninteresting_sentence_params) < 10:
                        uninteresting_sentence_params.append(
                            {
                                "word": word,
                                "article_url": url,
                                "sentence": sentence.string,
                                "meta": meta,
                                "bucket": "uninteresting-sentences",
                            }
                        )
                    continue

                if ok_word(word):
                    wkey = word
                    cache_flag = cache.get(wkey)
                    if not cache_flag:
                        # not in cache
                        # NLTK part of speech tag list: https://stackoverflow.com/a/38264311/87798
                        post_result = check_and_post_word(
                            word,
                            url,
                            sentence.string,
                            meta,
                            date_str,
                            site_name,
                            branch,
                        )
                        new_words_found += post_result.get('new_words_found')
                        # Multiply by 1 to cast the boolean into a number.
                        cache.set(wkey, 1 * post_result.get('example_exists'))

    if len(uninteresting_sentence_params) > 0:
        sentence_params = random.sample(uninteresting_sentence_params, 1)[0]
        word = sentence_params.get("word").lower()
        if word and get_uninteresting_count_for_word(word) < 1000:
            post(
                sentence_params.get('word'), sentence_params.get('article_url'),
                sentence_params.get('sentence'), sentence_params.get('meta'),
                date_str, site_name, branch
            )
            increment_uninteresting_count_for_word(word)
        else:
            logging.info(f"We already have 1000 sentences for {word}.")

    articles_processed += 1
    log_url_visit(url, site_name)
    return {'articles_processed': articles_processed, 'new_words_found': new_words_found}
