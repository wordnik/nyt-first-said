import os
import logging

def add_summary_line(s):
  summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
  if summary_path:
    with open(summary_path, "a") as f:
      print(s + "\n", file=f)
      f.close()
      logging.info(s)
  else:
    print("Summary line: %s" % s)
