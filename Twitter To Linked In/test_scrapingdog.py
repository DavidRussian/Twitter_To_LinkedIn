import requests

api_key = "695db68908fe62aef5eb0947"
tweet_id = "2008510312107188229"

# Test the endpoint
api_url = "http://api.scrapingdog.com/x/post"
params = {"api_key": api_key, "tweetId": tweet_id}

print(f"Testing: {api_url}")
print(f"Params: {params}")
print()

response = requests.get(api_url, params=params, timeout=60)

print(f"Status Code: {response.status_code}")
print(f"Response Headers: {dict(response.headers)}")
print()
print(f"Response Body:")
print(response.text)
