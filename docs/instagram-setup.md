# Publishing to Instagram

`carousel publish` posts one approved carousel through the Instagram API with Instagram Login. It is a dry run unless you add `--live`.

```bash
carousel render  <folder> --format jpeg
carousel approve <folder>            # shows slides folder, caption and digest; type "approve"
carousel publish <folder>            # dry run: shows the plan, sends nothing
carousel publish <folder> --live     # posts, then adds a row to posted.csv
```

`approve` writes `approval.json`, tied to the exact slides and caption. Any later edit voids it. Where there is no terminal (an agent running on your words), it only prints a digest; `--digest <digest>` then approves that version. An agent must not pass `--digest` before you have approved.

## What only you can do (once)

1. **Use a professional account.** In the Instagram app, switch the account to Business or Creator. Personal accounts cannot use the API. No Facebook Page is needed for this route.
2. **Create a Meta app** of type Business at [developers.facebook.com/apps](https://developers.facebook.com/apps) and add the Instagram product. For your own account, Standard Access is enough, so no App Review.
3. **Generate a token.** App Dashboard > Instagram > API setup with Instagram login > Generate token, then log in to the account. It needs `instagram_business_basic` and `instagram_business_content_publish`. If your account is not offered, add it to the app's roles first and accept the invitation in Instagram (step based on general knowledge, not confirmed in the pages read).
4. **Create a GitHub token** for the image host: a [fine-grained token](https://github.com/settings/personal-access-tokens/new) limited to the media repository, with Contents: read and write.
5. **Store both as environment variables** where you run the command. Never put them in a file in this repository or in a chat.

```bash
export INSTAGRAM_ACCESS_TOKEN=...
export GITHUB_TOKEN=...
export TZ=Asia/Jakarta     # only so the date in posted.csv is your local date
```

`brand.handle` in `carousel.toml` must be the account the token belongs to; otherwise the script stops.

### Token renewal

The token lasts 60 days. An expired token cannot be renewed; you generate a new one as in step 3. To renew one that is at least 24 hours old and still valid, run this on your own computer and store the new value it prints:

```bash
curl -sG https://graph.instagram.com/refresh_access_token \
  -d grant_type=ig_refresh_token --data-urlencode "access_token=$INSTAGRAM_ACCESS_TOKEN"
```

## Where to run it

- **Your own computer:** works without network changes. Copy the finished folder there first.
- **The Claude cloud environment:** it currently blocks `graph.instagram.com`. Open the project's settings, edit the cloud environment's network access, and add `graph.instagram.com` to the allowed domains. `api.github.com` and `raw.githubusercontent.com` must be reachable too. Add the two tokens as environment variables of that environment, then start a new session. Everyone who can use the environment can read them.

## Where the images live

Instagram downloads each slide from a public URL when you publish; it does not accept an image upload. Options:

| Option | For | Against |
|---|---|---|
| **Public GitHub repository** (built in, `media_repo`) | Free, no new account | Slides are public just before the post and stay in git history; the branch grows with every post |
| Storage bucket such as Cloudflare R2 or S3 (`image_base_url`) | Made for this, files can be deleted | New account, upload step not built |

The built-in option commits the slides to the `carousel-media` branch of `media_repo`, only during `--live`. The images are needed only while publishing, so you may delete that branch at any time; the next post recreates it. Before calling Instagram, the script downloads each URL without credentials and compares it with the approved file.

GitHub is not designed as an image host. Whether Instagram's downloader accepts `raw.githubusercontent.com` is unproven until the first live post. If it refuses, nothing is posted and you can switch to `image_base_url`.

## If something goes wrong

Run the same command again. `publish.json` in the folder remembers an unfinished attempt, and the script asks Instagram what became of it before posting. If the message says Instagram did not confirm, look at the profile first.

`posted.csv` is ignored by git, because this repository is public, so keep it somewhere durable. `CAROUSEL_POSTED` sets another path.

## API facts used

Read in Meta's documentation on 2026-12-23, some of it as cached copies of unknown date.

| Fact | Value | Source |
|---|---|---|
| Image format | JPEG only | [Content publishing](https://developers.facebook.com/documentation/instagram-platform/content-publishing) |
| Slides | Up to 10, all cropped to the first slide's ratio | same |
| Media location | Public server at publishing time | same |
| Containers | Expire after 24 hours; 400 per 24 hours | [IG User Media](https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media/) |
| Image limits | 8 MB, 4:5 to 1.91:1, width 320 to 1440, sRGB | same |
| Caption | 2,200 characters, 30 hashtags, 20 @ tags | same |
| Posts per 24 hours | The docs say both 50 and 100, so the script asks the API for the account's own limit | [Publishing limit](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/content_publishing_limit) |
| Account and access | Professional; Standard Access for your own account | [Overview](https://developers.facebook.com/docs/instagram-platform/overview/) |
| Token | 60 days, renewable from 24 hours old until it expires | [Business Login](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/business-login) |
| API version | v27.0 | [Announcement](https://developers.facebook.com/blog/post/2026/11/04/introducing-graph-api-v27-and-marketing-api-v27/) |

The script does not set Instagram's AI label.
