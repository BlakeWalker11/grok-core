"""Read-only social-attention evidence. No configured feed means unknown."""
def summarize_mentions(posts, now):
    """Filter supplied public feed records. Return evidence, not an invented score.

    Each record must provide account ID, account creation epoch, post epoch and text.
    Missing age/time data is excluded. A normalization/calibration rule still needs
    to be defined and tested before these counts can become a 0–1 PULSE score.
    """
    seen_text=set()
    accounts=set()
    count=0
    for p in posts:
        try:
            text=" ".join(p["text"].casefold().split())
            valid=(now-60<=p["posted_at"]<=now and
                   p["created_at"]<=now-30*86400 and bool(p["account"]) and bool(text))
        except (KeyError,TypeError,AttributeError):
            continue
        if not valid or text in seen_text:
            continue
        seen_text.add(text)
        accounts.add(p["account"])
        count+=1
    return {"mentions_1m":count,"distinct_accounts":len(accounts),"score":None,
            "reason":"Normalization and verified feed not configured"}


def main():
    return {"score":None,"status":"UNKNOWN","reason":"No verified attention feed configured"}
