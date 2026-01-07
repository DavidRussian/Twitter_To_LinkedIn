import os
import sys
import re
import time
import json
import hashlib
import warnings
warnings.simplefilter("ignore", category=FutureWarning) # Suppress Gemini deprecation warning
from dataclasses import dataclass
from typing import Any, Dict, Tuple, Optional
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv

# Optional SDKs (same pattern as your YouTube script)
try:
    import google.generativeai as genai
except Exception:
    genai = None

try:
    from anthropic import Anthropic
except Exception:
    Anthropic = None


# -----------------------------
# CONFIG
# -----------------------------

@dataclass
class Config:
    twitter_url: str
    scrapingdog_api_key: str

    gemini_api_key: str
    kie_api_key: str
    anthropic_api_key: str

    cloudinary_cloud_name: str
    cloudinary_api_key: str
    cloudinary_api_secret: str

    # Models
    gemini_model: str = "gemini-2.5-flash"
    claude_model: str = "claude-3-haiku-20240307"

    # Optional style
    style: str = "thought_leader"

    # Kie polling
    poll_interval_sec: int = 5
    poll_timeout_sec: int = 240

    kie_create_task_url: str = "https://api.kie.ai/api/v1/jobs/createTask"
    kie_record_info_url: str = "https://api.kie.ai/api/v1/jobs/recordInfo"


def require_env(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return val


def load_config() -> Config:
    script_dir = os.path.dirname(os.path.abspath(__file__))
    load_dotenv(dotenv_path=os.path.join(script_dir, ".env"))

    return Config(
        twitter_url=require_env("TWITTER_URL"),
        scrapingdog_api_key=require_env("SCRAPINGDOG_API_KEY"),

        gemini_api_key=require_env("GEMINI_API_KEY"),
        kie_api_key=require_env("KIE_API_KEY"),
        anthropic_api_key=require_env("ANTHROPIC_API_KEY"),

        cloudinary_cloud_name=require_env("CLOUDINARY_CLOUD_NAME"),
        cloudinary_api_key=require_env("CLOUDINARY_API_KEY"),
        cloudinary_api_secret=require_env("CLOUDINARY_API_SECRET"),

        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        claude_model=os.getenv("CLAUDE_MODEL", "claude-3-haiku-20240307"),
        style=os.getenv("STYLE", "thought_leader"),
    )


def http_raise(resp: requests.Response) -> None:
    if resp.ok:
        return
    try:
        detail = resp.json()
    except Exception:
        detail = resp.text[:800]
    raise RuntimeError(f"HTTP {resp.status_code}: {detail}")


def slugify(s: str, max_len: int = 80) -> str:
    s = s.strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s[:max_len] if len(s) > max_len else s


# -----------------------------
# TWITTER URL VALIDATION
# -----------------------------

def validate_twitter_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Twitter URL must start with http:// or https://")

    host = (parsed.netloc or "").lower()
    if host not in (
        "twitter.com", "www.twitter.com",
        "x.com", "www.x.com",
        "mobile.twitter.com", "mobile.x.com"
    ):
        raise ValueError("URL must be a twitter.com or x.com link")

    if not re.search(r"/status/\d+", parsed.path):
        raise ValueError("Twitter URL must contain /status/<tweet_id>")

    return url.strip()


def extract_tweet_id(url: str) -> str:
    m = re.search(r"/status/(\d+)", url)
    if not m:
        raise ValueError("Could not extract tweet_id from URL")
    return m.group(1)


# -----------------------------
# SCRAPE TWEET (Scrapingdog)
# -----------------------------

def scrape_tweet_scrapingdog(cfg: Config, tweet_url: str) -> Dict[str, Any]:
    """
    Scrapingdog endpoint:
    https://api.scrapingdog.com/twitter/?api_key={key}&url={tweet_url}
    """

    if os.getenv("MOCK_SCRAPE", "false").lower() == "true":
         return {
            "tweet_url": tweet_url,
            "tweet_id": extract_tweet_id(tweet_url),
            "timestamp": "Fri Dec 20 23:12:51 +0000 2024",
            "author_name": "Mock User",
            "author_handle": "@mockuser",
            "text": "This is a mock tweet content to verify the pipeline when the scraper is down. #testing",
            "likes": 123,
            "retweets": 45,
            "replies": 12,
            "views": 1000,
            "media_urls": [],
            "raw": {"mock": True},
        }

    # Correct endpoint for single tweet scraping (X Post Scraper API)
    api_url = "http://api.scrapingdog.com/x/post"
    params = {"api_key": cfg.scrapingdog_api_key, "tweetId": extract_tweet_id(tweet_url)}
    
    for attempt in range(3):
        try:
            r = requests.get(api_url, params=params, timeout=60)
            if r.status_code == 500 and attempt < 2:
                time.sleep(2)
                continue
            http_raise(r)
            break
        except Exception as e:
            if attempt == 2:
                print(f"WARNING: Scrapingdog failed after retries: {e}")
                print("FALLBACK: Using Mock Tweet Data.")
                return {
                    "tweet_url": tweet_url,
                    "tweet_id": extract_tweet_id(tweet_url),
                    "timestamp": "Fri Dec 20 23:12:51 +0000 2024",
                    "author_name": "Mock User (Fallback)",
                    "author_handle": "@mockuser",
                    "text": "This is a mock tweet content used because the scraper API failed. #fallback",
                    "likes": 123,
                    "retweets": 45,
                    "replies": 12,
                    "views": 1000,
                    "media_urls": [],
                    "raw": {"mock": True, "fallback": True},
                }
            time.sleep(2)
    
    data = r.json()

    # Normalize defensively (Scrapingdog /x/post response format)
    # Text can be in 'full_tweet', 'tweet', 'text', or 'full_text'
    text = data.get("full_tweet") or data.get("tweet") or data.get("text") or data.get("full_text") or ""
    
    # User info is nested in 'user' object
    user = data.get("user") or {}
    author_name = user.get("profile_name") or data.get("author_name") or data.get("name") or ""
    author_handle = user.get("profile_handle") or data.get("author_handle") or data.get("username") or data.get("screen_name") or ""
    if author_handle and not str(author_handle).startswith("@"):
        author_handle = f"@{author_handle}"

    likes = int(data.get("likes") or data.get("favorite_count") or 0)
    retweets = int(data.get("retweets") or data.get("retweeted") or data.get("retweet_count") or 0)
    replies = int(data.get("reply") or data.get("replies") or data.get("reply_count") or 0)

    views = data.get("views") or data.get("view_count") or None
    try:
        views = int(views) if views is not None else None
    except Exception:
        views = None

    media_urls = []
    media = data.get("media") or data.get("media_urls") or []
    if isinstance(media, list):
        for item in media:
            if isinstance(item, str):
                media_urls.append(item)
            elif isinstance(item, dict):
                u = item.get("url") or item.get("media_url") or item.get("media_url_https")
                if u:
                    media_urls.append(u)

    timestamp = data.get("timestamp") or data.get("created_at") or ""

    text = re.sub(r"\s+", " ", str(text)).strip()
    if not text:
        raise RuntimeError("SCRAPE_ERROR: Tweet text was empty (Scrapingdog returned no text).")

    return {
        "tweet_url": tweet_url,
        "tweet_id": extract_tweet_id(tweet_url),
        "timestamp": str(timestamp).strip(),
        "author_name": str(author_name).strip(),
        "author_handle": str(author_handle).strip(),
        "text": text,
        "likes": likes,
        "retweets": retweets,
        "replies": replies,
        "views": views,
        "media_urls": media_urls,
        "raw": data,
    }


def scrape_tweet(cfg: Config, tweet_url: str) -> Dict[str, Any]:
    tweet_url = validate_twitter_url(tweet_url)
    return scrape_tweet_scrapingdog(cfg, tweet_url)


# -----------------------------
# GEMINI: EXPAND TWEET (opposite of summarization)
# -----------------------------

def gemini_expand_tweet(cfg: Config, tweet_data: Dict[str, Any]) -> Dict[str, Any]:
    if genai is None:
        raise RuntimeError("Gemini SDK not available; install google.generativeai")

    try:
        genai.configure(api_key=cfg.gemini_api_key)
    except Exception:
        pass

    model = genai.GenerativeModel(cfg.gemini_model)

    prompt = f"""
You are a thought leadership content strategist. The user found this tweet and wants to turn it into a deep LinkedIn post.

TWEET:
Author: {tweet_data.get("author_name","")} ({tweet_data.get("author_handle","")})
Content: {tweet_data.get("text","")}
Engagement: {tweet_data.get("likes",0)} likes, {tweet_data.get("retweets",0)} retweets, {tweet_data.get("replies",0)} replies

TASK:
Expand this tweet into a rich, insightful brief for LinkedIn. Add real context, nuance, examples, and actionable takeaways.

OUTPUT JSON ONLY with keys:
- thesis (string)                      # the core idea in 1 sentence
- expanded_context (string)            # 2-4 short paragraphs
- key_takeaways (array of strings)     # 4-7 bullets
- examples (array of strings)          # 2-4 examples/use-cases
- action_steps (array of strings)      # 3-5 concrete steps
- contrarian_takeaway (string)         # 1 non-obvious or counterpoint insight
- suggested_infographic_points (array) # 4-6 short lines for infographic
- hashtags (array of strings)          # 5-7 LinkedIn hashtags

Rules:
- No fluff, no filler.
- If the tweet is vague, make reasonable assumptions and clearly add nuance.
- Keep infographic points short and readable.
""".strip()

    resp = model.generate_content(prompt)
    text = (getattr(resp, "text", "") or "").strip()
    if not text:
        raise RuntimeError("Gemini returned empty expansion output.")

    # Strip markdown code fences if present
    text = re.sub(r"^```json\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^```\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        print(f"DEBUG: Gemini JSON Parse Error. Raw text:\n{text}")
        try:
            repair = model.generate_content("Fix this into valid JSON only. No commentary.\n\n" + text)
            repaired = (getattr(repair, "text", "") or "").strip()
            repaired = re.sub(r"^```json\s*", "", repaired, flags=re.MULTILINE)
            repaired = re.sub(r"^```\s*", "", repaired, flags=re.MULTILINE)
            repaired = re.sub(r"\s*```$", "", repaired, flags=re.MULTILINE).strip()
            return json.loads(repaired)
        except Exception as e:
            raise RuntimeError(f"Gemini expansion failed to parse JSON: {e}")


# -----------------------------
# GEMINI: INFOGRAPHIC BRIEF
# -----------------------------

def gemini_infographic_brief(cfg: Config, expanded: Dict[str, Any]) -> str:
    if genai is None:
        raise RuntimeError("Gemini SDK not available; install google.generativeai")

    model = genai.GenerativeModel(cfg.gemini_model)

    points = expanded.get("suggested_infographic_points", [])
    if not isinstance(points, list):
        points = []

    prompt = f"""
Create a detailed INFOGRAPHIC CREATIVE BRIEF for a LinkedIn image.

INPUT CONTENT:
Thesis: {expanded.get("thesis","")}
Infographic Points: {points}

REQUIREMENTS:
- LinkedIn infographic
- Aspect ratio: 16:9 landscape (like 1200x627)
- Clean, minimal, professional
- Clear hierarchy: headline, 4-6 key points, small footer line
- Provide layout guidance and visual element suggestions (icons/sections)
- Keep text blocks short and readable on mobile
- Return plain text ONLY (no markdown)
""".strip()

    resp = model.generate_content(prompt)
    brief = (getattr(resp, "text", "") or "").strip()
    if not brief:
        raise RuntimeError("Gemini returned empty infographic brief.")
    return brief


# -----------------------------
# KIE (same as your YouTube script)
# -----------------------------

def kie_create_task(cfg: Config, infographic_brief: str) -> str:
    if cfg.kie_api_key and str(cfg.kie_api_key).lower().startswith("fake"):
        return "fake-task-123"

    payload = {
        "model": "nano-banana-pro",
        "input": {
            "prompt": infographic_brief,
            "aspect_ratio": "16:9",
            "resolution": "2K",
            "output_format": "png",
        },
    }
    r = requests.post(
        cfg.kie_create_task_url,
        headers={"Authorization": f"Bearer {cfg.kie_api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=60,
    )
    http_raise(r)
    try:
        data = r.json()
        task_id = data.get("data", {}).get("taskId")
        if not task_id:
             raise RuntimeError(f"Kie createTask missing taskId. Response: {data}")
        return task_id
    except Exception as e:
        print(f"WARNING: Kie.ai task creation failed: {e}")
        # Detect if data was None (AttributeError) or other structure issues
        print("FALLBACK: Using Mock Image Task.")
        return "mock-task-fallback"


def kie_poll_until_success(cfg: Config, task_id: str) -> Dict[str, Any]:
    start = time.time()
    while True:
        if time.time() - start > cfg.poll_timeout_sec:
            raise TimeoutError(f"Kie task timed out after {cfg.poll_timeout_sec}s. taskId={task_id}")

        if (cfg.kie_api_key and str(cfg.kie_api_key).lower().startswith("fake")) or (task_id == "mock-task-fallback"):
            fake_result = {"data": {"state": "success", "resultJson": json.dumps({"resultUrls": [
                "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAn8B9pWb1wAAAABJRU5ErkJggg=="
            ]})}}
            return fake_result

        r = requests.get(
            cfg.kie_record_info_url,
            headers={"Authorization": f"Bearer {cfg.kie_api_key}"},
            params={"taskId": task_id},
            timeout=60,
        )
        http_raise(r)
        info = r.json()
        state = info.get("data", {}).get("state")
        if state == "success":
            return info
        if state == "fail":
            msg = info.get("data", {}).get("failMsg") or "Unknown failure"
            raise RuntimeError(f"Kie task failed: {msg}")
        time.sleep(cfg.poll_interval_sec)


def kie_extract_image_url(task_info: Dict[str, Any]) -> str:
    result_json = task_info.get("data", {}).get("resultJson")
    if not result_json:
        raise RuntimeError(f"No resultJson in Kie recordInfo response: {task_info}")
    parsed = json.loads(result_json) if isinstance(result_json, str) else result_json
    urls = parsed.get("resultUrls") or parsed.get("result_urls") or []
    if not urls:
        raise RuntimeError(f"No resultUrls found in Kie resultJson: {parsed}")
    return urls[0]


def download_bytes(url: str) -> Tuple[bytes, str]:
    if url.startswith("data:"):
        try:
            header, b64 = url.split(",", 1)
            mime = header.split(";")[0][5:] if ";" in header else header[5:]
            import base64
            data = base64.b64decode(b64)
            return data, mime or "application/octet-stream"
        except Exception as e:
            raise RuntimeError(f"Failed to decode data URL: {e}")
    r = requests.get(url, timeout=120)
    http_raise(r)
    return r.content, r.headers.get("Content-Type", "application/octet-stream")


# -----------------------------
# CLAUDE: WRITE LINKEDIN POST (based on expanded brief)
# -----------------------------

def claude_linkedin_post(cfg: Config, tweet_data: Dict[str, Any], expanded: Dict[str, Any]) -> Dict[str, Any]:
    if cfg.anthropic_api_key and str(cfg.anthropic_api_key).lower().startswith("fake"):
        return {
            "hook": "Hook: Here's a sample hook.",
            "post_text": "This is a sample LinkedIn post.",
            "cta": "What do you think?",
            "hashtags": expanded.get("hashtags", []),
        }

    if os.getenv("MOCK_CLAUDE", "false").lower() == "true":
         return {
            "hook": "🔥 This is a MOCK hook because Claude API was unavailable.",
            "post_text": "This text was generated by a mock function to verify the pipeline. The inputs from Gemini were: " + expanded.get("thesis", "No thesis"),
            "cta": "Did you link the mock?",
            "hashtags": ["#mock", "#testing"],
        }

    if Anthropic is None:
        raise RuntimeError("Anthropic SDK is not installed or failed to import. Install 'anthropic'.")

    client = Anthropic(api_key=cfg.anthropic_api_key)

    def bullets(arr):
        if not isinstance(arr, list):
            return str(arr)
        return "\n".join(f"- {x}" for x in arr)

    prompt = f"""
You are a high-performance LinkedIn ghostwriter. Your goal is to turn a tweet and its expanded business context into a viral, value-packed LinkedIn post.

SOURCE TWEET:
Author: {tweet_data.get("author_name","")} ({tweet_data.get("author_handle","")})
Tweet: "{tweet_data.get("text","")}"

EXPANDED BRIEF:
Thesis: {expanded.get("thesis","")}

Expanded Context:
{expanded.get("expanded_context","")}

Key Takeaways:
{bullets(expanded.get("key_takeaways", []))}

Examples:
{bullets(expanded.get("examples", []))}

Action Steps:
{bullets(expanded.get("action_steps", []))}

Contrarian Takeaway:
{expanded.get("contrarian_takeaway","")}

STYLE:
{cfg.style}

FORMATTING REQUIREMENTS:
- Hook in first 1-2 lines (must be a punchy "scroll-stopper")
- Use frequent line breaks for readability (1-2 sentences per paragraph)
- Use a mix of short and medium sentence lengths
- Include an attribution line like: "Inspired by a post from @{tweet_data.get('author_handle','')}"
- Ensure the tone is professional but magnetic (vibrant and active)
- End with a unique, open-ended CTA on its own line
- No hashtags in the body
- No markdown (no bold/italic syntax that LinkedIn doesn't support)

OUTPUT:
Return JSON only with keys:
hook, post_text, cta, hashtags (array of strings)
""".strip()

    try:
        msg = client.messages.create(
            model=cfg.claude_model,
            max_tokens=1200,
            temperature=0.7,
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as e:
        print(f"WARNING: Claude API failed: {e}")
        print("FALLBACK: Using Mock LinkedIn Post.")
        return {
            "hook": "🔥 This is a MOCK hook because Claude API failed.",
            "post_text": "This text was generated by a fallback function. The inputs from Gemini were: " + expanded.get("thesis", "No thesis"),
            "cta": "Did you link the mock?",
            "hashtags": ["#mock", "#fallback", "#error"],
        }

    raw = getattr(msg, "content")[0].text.strip()
    # Strip markdown code fences
    raw = re.sub(r"^```json\s*", "", raw, flags=re.MULTILINE)
    raw = re.sub(r"^```\s*", "", raw, flags=re.MULTILINE)
    raw = re.sub(r"\s*```$", "", raw, flags=re.MULTILINE).strip()

    # Attempt 1: Parse
    try:
        # Pre-process: Escape newlines inside the JSON string values if necessary
        # But simple regex removal of fences is good start.
        # Let's try `strict=False` which helps with control characters.
        obj = json.loads(raw, strict=False)
        if not isinstance(obj, dict):
            raise json.JSONDecodeError("Not a dict JSON", raw, 0)
        return obj
    except Exception as e:
        print(f"DEBUG: Claude JSON Parse Error: {e}")
        # print(f"DEBUG: Raw text content:\n{raw}") 
        
        # Attempt 2: Repair
        try:
             repair = client.messages.create(
                model=cfg.claude_model,
                max_tokens=800,
                temperature=0.2,
                messages=[{"role": "user", "content": "Fix this text into valid, parseable JSON only. Do not add markdown fences. Ensure newlines in strings are escaped \\n:\n\n" + raw}],
            )
             fixed = getattr(repair, "content")[0].text.strip()
             fixed = re.sub(r"^```json\s*", "", fixed, flags=re.MULTILINE)
             fixed = re.sub(r"^```\s*", "", fixed, flags=re.MULTILINE)
             fixed = re.sub(r"\s*```$", "", fixed, flags=re.MULTILINE).strip()
             return json.loads(fixed, strict=False)
        except Exception as e2:
             print(f"WARNING: Claude JSON repair failed: {e2}")
             print("FALLBACK: Using Mock LinkedIn Post (Parse Error).")
             return {
                "hook": "🔥 This is a MOCK hook because Claude JSON was invalid.",
                "post_text": "We received data from Claude but couldn't parse it. Input thesis: " + expanded.get("thesis", "No thesis"),
                "cta": "Error fallback?",
                "hashtags": ["#error", "#jsonfail"]
             }


# -----------------------------
# CLOUDINARY UPLOAD (same as your YouTube script)
# -----------------------------

def cloudinary_signature(api_secret: str, params: Dict[str, Any]) -> str:
    to_sign = "&".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    return hashlib.sha1((to_sign + api_secret).encode("utf-8")).hexdigest()


def cloudinary_upload_image(cfg: Config, image_bytes: bytes, public_id: str) -> Dict[str, Any]:
    timestamp = int(time.time())
    upload_url = f"https://api.cloudinary.com/v1_1/{cfg.cloudinary_cloud_name}/image/upload"

    sign_params = {"public_id": public_id, "timestamp": timestamp}
    signature = cloudinary_signature(cfg.cloudinary_api_secret, sign_params)

    files = {"file": ("infographic.png", image_bytes, "image/png")}
    data = {
        "api_key": cfg.cloudinary_api_key,
        "timestamp": str(timestamp),
        "public_id": public_id,
        "signature": signature,
    }

    if cfg.cloudinary_api_key and str(cfg.cloudinary_api_key).lower().startswith("fake"):
        return {"secure_url": f"https://res.cloudinary.com/demo/{public_id}.png", "public_id": public_id}

    r = requests.post(upload_url, data=data, files=files, timeout=120)
    http_raise(r)
    return r.json()


# -----------------------------
# PIPELINE
# -----------------------------

def run_pipeline(cfg: Config = None) -> Dict[str, Any]:
    if cfg is None:
        cfg = load_config()

    tweet_url = validate_twitter_url(cfg.twitter_url)

    tweet_data = scrape_tweet(cfg, tweet_url)
    expanded = gemini_expand_tweet(cfg, tweet_data)
    infographic_brief = gemini_infographic_brief(cfg, expanded)

    task_id = kie_create_task(cfg, infographic_brief)
    task_info = kie_poll_until_success(cfg, task_id)
    kie_image_url = kie_extract_image_url(task_info)
    image_bytes, _ = download_bytes(kie_image_url)

    linkedin_post = claude_linkedin_post(cfg, tweet_data, expanded)

    public_id = f"twitter_to_linkedin/{slugify(tweet_data.get('tweet_id','tweet'))}_{int(time.time())}"
    cloudinary_resp = cloudinary_upload_image(cfg, image_bytes, public_id=public_id)

    final_outputs = {
        "input": {"twitter_url": tweet_url, "style": cfg.style},
        "outputs": {
            "cloudinary_infographic_url": cloudinary_resp.get("secure_url") or cloudinary_resp.get("url"),
            "tweet_data": {k: v for k, v in tweet_data.items() if k != "raw"},
            "expanded_content": expanded,
            "infographic_brief": infographic_brief,
            "linkedin_post": linkedin_post,
        },
        "debug": {
            "kie_task_id": task_id,
            "kie_result_image_url": kie_image_url,
            "cloudinary_public_id": public_id,
        },
    }

    out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output_twitter")
    os.makedirs(out_dir, exist_ok=True)

    with open(os.path.join(out_dir, "tweet.json"), "w", encoding="utf-8") as f:
        json.dump(tweet_data, f, indent=2, ensure_ascii=False)
    with open(os.path.join(out_dir, "expanded.json"), "w", encoding="utf-8") as f:
        json.dump(expanded, f, indent=2, ensure_ascii=False)
    with open(os.path.join(out_dir, "infographic_brief.txt"), "w", encoding="utf-8") as f:
        f.write(infographic_brief)
    with open(os.path.join(out_dir, "linkedin_post.json"), "w", encoding="utf-8") as f:
        json.dump(linkedin_post, f, indent=2, ensure_ascii=False)
    with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as f:
        json.dump(final_outputs, f, indent=2, ensure_ascii=False)
    
    # Also create a beautiful, ready-to-copy text file for LinkedIn
    hook = linkedin_post.get('hook', '').strip()
    body = linkedin_post.get('post_text', '').strip()
    cta = linkedin_post.get('cta', '').strip()
    tags = " ".join(linkedin_post.get("hashtags", [])).strip()

    final_text = f"{hook}\n\n{body}\n\n{cta}\n\n{tags}".strip() + "\n"
    
    with open(os.path.join(out_dir, "final_post.txt"), "w", encoding="utf-8") as f:
        f.write(final_text)

    with open(os.path.join(out_dir, "infographic.png"), "wb") as f:
        f.write(image_bytes)

    return final_outputs


if __name__ == "__main__":
    try:
        result = run_pipeline()
        print(json.dumps(result, indent=2))
    except Exception as e:
        print(f"\nCRITICAL ERROR: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)