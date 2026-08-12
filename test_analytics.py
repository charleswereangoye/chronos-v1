import json, asyncio
from twikit import Client
from shared.config import STATE_FILE_PATH, X_USERNAME

async def test():
    client = Client('en-US')
    with open(STATE_FILE_PATH, "r", encoding="utf-8") as f:
        cookie_data = json.load(f)
    cookies_list = cookie_data.get("cookies", cookie_data) if isinstance(cookie_data, dict) else cookie_data
    cookies_dict = {c['name']: c['value'] for c in cookies_list}
    client.set_cookies(cookies_dict)
    
    try:
        user = await client.get_user_by_screen_name(X_USERNAME)
        tweets = await user.get_tweets("Tweets", count=5)
        print("Success! Tweets:", len(tweets))
        likes = sum([int(getattr(t, 'favorite_count', 0) or 0) for t in tweets])
        print("Likes:", likes)
    except Exception as e:
        print(f"Failed: {e}")

asyncio.run(test())
