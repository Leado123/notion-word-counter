import hashlib
import hmac
import os
import re
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from notion_client import Client

app = FastAPI()

NOTION_TOKEN = os.environ["NOTION_TOKEN"]
WEBHOOK_SECRET = os.getenv("NOTION_WEBHOOK_SECRET", "")
WORD_COUNT_PROP = os.getenv("WORD_COUNT_PROP", "Word Count")

notion = Client(auth=NOTION_TOKEN)


def extract_words_excluding_bullets(block_id: str) -> int:
    """Recursively counts words across blocks while skipping bulleted_list_item."""
    total_words = 0
    cursor = None

    while True:
        response = notion.blocks.children.list(block_id=block_id, start_cursor=cursor)
        for block in response.get("results", []):
            block_type = block.get("type")

            # Skip bulleted list items (and any sub-bullets nested inside them)
            if block_type == "bulleted_list_item":
                continue

            # Extract plain text from the block's rich_text array if present
            block_data = block.get(block_type, {})
            rich_text = block_data.get("rich_text", [])
            text = "".join(item.get("plain_text", "") for item in rich_text).strip()

            if text:
                total_words += len(re.findall(r"\S+", text))

            # Recursively check child blocks (e.g., inside toggles, callouts, columns)
            if block.get("has_children"):
                total_words += extract_words_excluding_bullets(block["id"])

        if not response.get("has_more"):
            break
        cursor = response.get("next_cursor")

    return total_words


def process_page_update(page_id: str):
    """Calculates the word count and updates the Notion page property."""
    try:
        # Ensure the page actually has the target Word Count property before updating
        page = notion.pages.retrieve(page_id=page_id)
        if WORD_COUNT_PROP not in page.get("properties", {}):
            return

        count = extract_words_excluding_bullets(page_id)
        notion.pages.update(
            page_id=page_id,
            properties={WORD_COUNT_PROP: {"number": count}},
        )
        print(f"Updated page {page_id} -> {count} words")
    except Exception as e:
        print(f"Error processing page {page_id}: {e}")


@app.get("/")
def health():
    return {"status": "ok"}


@app.post("/webhook")
async def notion_webhook(request: Request, background_tasks: BackgroundTasks):
    raw_body = await request.body()
    payload = await request.json()

    # 1. Handle Notion's one-time webhook subscription verification
    if "verification_token" in payload:
        print("=== NOTION VERIFICATION TOKEN ===")
        print(payload["verification_token"])
        print("=================================")
        return {"ok": True}

    # 2. Verify HMAC-SHA256 signature if NOTION_WEBHOOK_SECRET is configured
    if WEBHOOK_SECRET:
        signature = request.headers.get("X-Notion-Signature", "")
        expected = "sha256=" + hmac.new(
            WEBHOOK_SECRET.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise HTTPException(status_code=401, detail="Invalid signature")

    # 3. Process page.content_updated events in the background
    if payload.get("type") == "page.content_updated":
        entity = payload.get("entity", {})
        if entity.get("type") == "page" and entity.get("id"):
            background_tasks.add_task(process_page_update, entity["id"])

    return {"ok": True}


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "3000"))
    uvicorn.run("main:app", host="0.0.0.0", port=port)
