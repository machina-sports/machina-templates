def _sv_first_image_url(item):
    # SociaVault returns image_versions2.candidates as a dict ({"0": {...}})
    # OR a list depending on the account/endpoint. Normalize and guard the
    # index so a dict-shaped response doesn't raise KeyError(0).
    if not isinstance(item, dict):
        return ""
    iv = item.get("image_versions2")
    cands = iv.get("candidates") if isinstance(iv, dict) else None
    if isinstance(cands, dict):
        cands = list(cands.values())
    if isinstance(cands, list) and cands and isinstance(cands[0], dict):
        url = cands[0].get("url", "")
        if url:
            return url
    return item.get("thumbnail_url", "") or ""


def get_credits(request_data):
    import json
    import urllib.request
    import urllib.error
    import urllib.parse
    import time
    BASE_URL = "https://api.sociavault.com/v1"

    def _request(endpoint, params=None, api_key=None):
        url = f"{BASE_URL}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in clean.items())
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "MachinaSports/1.0 (+https://machina.gg)")
        if api_key:
            req.add_header("X-API-Key", api_key)
        # Retry-with-backoff: SociaVault's scrape endpoints are flaky under
        # sustained load (intermittent 404 "Account doesn't exist", empty/unknown
        # errors, transient 5xx/429). Retry those; never retry 400/401.
        last_err = None
        for _attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = json.loads(resp.read().decode())
                if isinstance(raw, dict) and "success" in raw:
                    if not raw.get("success"):
                        return {"error": True, "message": raw.get("message", "API returned success=false")}
                    return raw.get("data", raw)
                return raw
            except urllib.error.HTTPError as e:
                body = e.read().decode() if e.fp else ""
                last_err = {"error": True, "status_code": e.code, "message": body}
                if e.code in (400, 401):
                    return last_err
            except Exception as e:
                last_err = {"error": True, "message": str(e)}
            if _attempt < 2:
                time.sleep(1.5 * (2 ** _attempt))
        return last_err

    try:
        headers = request_data.get("headers", {})
        api_key = headers.get("api_key", "")
        if not api_key:
            return {"status": False, "data": None, "message": "API key is required. Set the SociaVault-API-Key secret."}

        response = _request("/credits", api_key=api_key)
        if isinstance(response, dict) and response.get("error"):
            status_code = response.get("status_code", "unknown")
            if status_code == 401:
                return {"status": False, "data": None, "message": "Invalid API key. Please check your SociaVault-API-Key secret."}
            return {"status": False, "data": None, "message": f"API error ({status_code}): {response.get('message', '')}"}

        if not isinstance(response, dict) or response.get("credits") is None:
            return {"status": False, "data": None, "message": "Missing credit balance"}

        return {
            "status": True,
            "data": {
                "credits": response["credits"],
                "subscription_status": response.get("subscription_status", "unknown")
            },
            "message": f"Credits: {response['credits']}"
        }
    except Exception as e:
        return {"status": False, "data": None, "message": f"Error fetching credits: {str(e)}"}


def instagram_get_profile(request_data):
    import json
    import urllib.request
    import urllib.error
    import urllib.parse
    import time
    BASE_URL = "https://api.sociavault.com/v1"

    def _request(endpoint, params=None, api_key=None):
        url = f"{BASE_URL}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in clean.items())
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "MachinaSports/1.0 (+https://machina.gg)")
        if api_key:
            req.add_header("X-API-Key", api_key)
        # Retry-with-backoff: SociaVault's scrape endpoints are flaky under
        # sustained load (intermittent 404 "Account doesn't exist", empty/unknown
        # errors, transient 5xx/429). Retry those; never retry 400/401.
        last_err = None
        for _attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = json.loads(resp.read().decode())
                if isinstance(raw, dict) and "success" in raw and "credits_used" in raw:
                    if not raw.get("success"):
                        return {"error": True, "message": raw.get("message", "API returned success=false")}
                    return raw.get("data", raw)
                return raw
            except urllib.error.HTTPError as e:
                body = e.read().decode() if e.fp else ""
                last_err = {"error": True, "status_code": e.code, "message": body}
                if e.code in (400, 401):
                    return last_err
            except Exception as e:
                last_err = {"error": True, "message": str(e)}
            if _attempt < 2:
                time.sleep(1.5 * (2 ** _attempt))
        return last_err

    def _check_error(response):
        if isinstance(response, dict) and response.get("error"):
            status_code = response.get("status_code", "unknown")
            if status_code == 401:
                return {"status": False, "data": None, "message": "Invalid API key. Please check your SociaVault-API-Key secret."}
            if status_code == 402:
                return {"status": False, "data": None, "message": "Insufficient credits. Please top up your SociaVault account."}
            return {"status": False, "data": None, "message": f"API error ({status_code}): {response.get('message', '')}"}
        return None

    try:
        headers = request_data.get("headers", {})
        params = request_data.get("params", {})
        api_key = headers.get("api_key", "")
        if not api_key:
            return {"status": False, "data": None, "message": "API key is required. Set the SociaVault-API-Key secret."}

        raw_handle = params.get("handle", "")
        handle = str(raw_handle).strip() if raw_handle else ""
        if not handle or handle in ("[]", "None"):
            return {"status": False, "data": None, "message": "Parameter 'handle' is required (Instagram username)."}

        trim = params.get("trim", "true")
        response = _request("/scrape/instagram/profile", params={"handle": handle, "trim": trim}, api_key=api_key)

        err = _check_error(response)
        if err:
            return err

        user = response.get("data", {}).get("user", {}) if isinstance(response.get("data"), dict) else {}
        if not user:
            user = response.get("user", {})
        if not user:
            return {"status": False, "data": None, "message": f"No profile data returned for handle '{handle}'."}

        # Some public profiles hide individual counts. A hidden count is None and
        # listed in missing_counts, never zero. The caller may pass its last known
        # values for the same handle; a reused value is listed in carried_counts.
        def _count(edge):
            value = user.get(edge)
            count = value.get("count") if isinstance(value, dict) else None
            return None if count is None else int(count)

        counts = {
            "followers_count": _count("edge_followed_by"),
            "following_count": _count("edge_follow"),
            "media_count": _count("edge_owner_to_timeline_media"),
        }
        carried = []
        previous = params.get("previous_counts")
        # Without any current count the response is not evidence of a live profile.
        if (isinstance(previous, dict) and any(c is not None for c in counts.values())
                and str(user.get("username") or "").lower() == handle.lower()
                == str(previous.get("handle") or "").lower()):
            for field, count in counts.items():
                if count is None and type(previous.get(field)) is int and previous[field] >= 0:
                    counts[field] = previous[field]
                    carried.append(field)

        profile = {
            "user_id": str(user.get("id", "")),
            "username": str(user.get("username", "")),
            "full_name": str(user.get("full_name", "")),
            "biography": str(user.get("biography", "") or ""),
            **counts,
            "missing_counts": [field for field, count in counts.items() if count is None],
            "carried_counts": carried,
            "is_verified": bool(user.get("is_verified", False)),
            "is_private": bool(user.get("is_private", False)),
            "profile_pic_url": str(user.get("profile_pic_url_hd", user.get("profile_pic_url", "")) or ""),
            "external_url": str(user.get("external_url", "") or ""),
            "category": str(user.get("category_name", "") or ""),
        }

        recent_videos = []
        try:
            video_edges = user.get("edge_felix_video_timeline", {})
            if isinstance(video_edges, dict):
                edges = video_edges.get("edges", [])
                if isinstance(edges, dict):  # SociaVault returns edges as {"0": {...}, ...}
                    edges = list(edges.values())
                if isinstance(edges, list):
                    for edge in edges[:10]:
                        if not isinstance(edge, dict):
                            continue
                        node = edge.get("node", {})
                        if not isinstance(node, dict):
                            continue
                        caption_text = ""
                        cap_edges = node.get("edge_media_to_caption", {})
                        if isinstance(cap_edges, dict):
                            cap_list = cap_edges.get("edges", [])
                            if isinstance(cap_list, dict):
                                cap_list = list(cap_list.values())
                            if isinstance(cap_list, list) and len(cap_list) > 0:
                                cap_node = cap_list[0]
                                if isinstance(cap_node, dict):
                                    caption_text = str(cap_node.get("node", {}).get("text", "") or "")
                        like_data = node.get("edge_liked_by", node.get("edge_media_preview_like", {}))
                        like_count = int(like_data.get("count", 0)) if isinstance(like_data, dict) else 0
                        recent_videos.append({
                            "id": str(node.get("id", "")),
                            "shortcode": str(node.get("shortcode", "")),
                            "caption": caption_text,
                            "view_count": int(node.get("video_view_count", 0) or 0),
                            "like_count": like_count,
                            "comment_count": int(node.get("edge_media_to_comment", {}).get("count", 0)) if isinstance(node.get("edge_media_to_comment"), dict) else 0,
                            "taken_at": node.get("taken_at_timestamp", ""),
                            "thumbnail_url": str(node.get("thumbnail_src", "") or ""),
                        })
        except Exception:
            recent_videos = []

        return {
            "status": True,
            "data": {
                "profile": profile,
                "recent_videos": recent_videos,
                "platform": "instagram"
            },
            "message": f"Profile retrieved for @{profile.get('username', handle)}: {profile.get('followers_count', 0)} followers"
        }
    except Exception as e:
        return {"status": False, "data": None, "message": f"Error fetching Instagram profile: {str(e)}"}


def instagram_get_posts(request_data):
    import json
    import urllib.request
    import urllib.error
    import urllib.parse
    import time
    BASE_URL = "https://api.sociavault.com/v1"

    def _request(endpoint, params=None, api_key=None):
        url = f"{BASE_URL}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in clean.items())
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "MachinaSports/1.0 (+https://machina.gg)")
        if api_key:
            req.add_header("X-API-Key", api_key)
        # Retry-with-backoff: SociaVault's scrape endpoints are flaky under
        # sustained load (intermittent 404 "Account doesn't exist", empty/unknown
        # errors, transient 5xx/429). Retry those; never retry 400/401.
        last_err = None
        for _attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = json.loads(resp.read().decode())
                if isinstance(raw, dict) and "success" in raw and "credits_used" in raw:
                    if not raw.get("success"):
                        return {"error": True, "message": raw.get("message", "API returned success=false")}
                    return raw.get("data", raw)
                return raw
            except urllib.error.HTTPError as e:
                body = e.read().decode() if e.fp else ""
                last_err = {"error": True, "status_code": e.code, "message": body}
                if e.code in (400, 401):
                    return last_err
            except Exception as e:
                last_err = {"error": True, "message": str(e)}
            if _attempt < 2:
                time.sleep(1.5 * (2 ** _attempt))
        return last_err

    def _check_error(response):
        if isinstance(response, dict) and response.get("error"):
            status_code = response.get("status_code", "unknown")
            if status_code == 401:
                return {"status": False, "data": None, "message": "Invalid API key. Please check your SociaVault-API-Key secret."}
            if status_code == 402:
                return {"status": False, "data": None, "message": "Insufficient credits. Please top up your SociaVault account."}
            return {"status": False, "data": None, "message": f"API error ({status_code}): {response.get('message', '')}"}
        return None

    def _normalize_post(item):
        caption_text = ""
        caption = item.get("caption", {})
        if isinstance(caption, dict):
            caption_text = caption.get("text", "")
        elif isinstance(caption, str):
            caption_text = caption
        post = {
            "id": item.get("id", ""),
            "shortcode": item.get("code", item.get("shortcode", "")),
            "media_type": item.get("media_type", 0),
            "taken_at": item.get("taken_at", ""),
            "caption": caption_text,
            "play_count": item.get("play_count", 0),
            "comment_count": item.get("comment_count", 0),
            "like_count": item.get("like_count", 0),
            "image_url": _sv_first_image_url(item),
            "video_url": item.get("video_url", ""),
        }

        if params.get("attribution") is True:
            # A publisher page can include collaborative posts with a different author.
            def handles(rows):
                if isinstance(rows, dict):
                    rows = rows.values()
                return sorted({str((row.get("user") or row).get("username") or "").lower()
                               for row in (rows or []) if isinstance(row, dict)
                               and isinstance(row.get("user") or row, dict)} - {""})
            tags = item.get("usertags") or {}
            post.update(tagged=handles(tags.get("in", []) if isinstance(tags, dict) else []),
                        coauthors=handles(item.get("coauthor_producers")),
                        author=(handles([item.get("user")]) or [None])[0])
            for metric in ("play_count", "like_count", "comment_count"):
                count = item.get(metric)
                post[metric] = count if type(count) is int and count >= 0 else None
        return post

    try:
        headers = request_data.get("headers", {})
        params = request_data.get("params", {})
        api_key = headers.get("api_key", "")
        if not api_key:
            return {"status": False, "data": None, "message": "API key is required. Set the SociaVault-API-Key secret."}

        raw_handle = params.get("handle", "")
        handle = str(raw_handle).strip() if raw_handle else ""
        if not handle or handle in ("[]", "None"):
            return {"status": False, "data": None, "message": "Parameter 'handle' is required (Instagram username)."}

        query = {"handle": handle}
        if params.get("next_max_id"):
            query["next_max_id"] = str(params["next_max_id"])

        response = _request("/scrape/instagram/posts", params=query, api_key=api_key)

        err = _check_error(response)
        if err:
            return err

        data = response if isinstance(response, dict) else {}
        # Unwrap inner envelope if present (scrape endpoints return {success, data: {actual_data}})
        if isinstance(data.get("data"), (dict, list)):
            data = data.get("data", data)
        # API returns items as dict with numeric string keys {"0": {...}, "1": {...}} — convert to list
        items_raw = data.get("items", data.get("posts", []))
        if isinstance(items_raw, dict):
            items = list(items_raw.values())
        elif isinstance(items_raw, list):
            items = items_raw
        else:
            items = []

        posts = []
        for item in items:
            if isinstance(item, dict):
                posts.append(_normalize_post(item))
        next_max_id = data.get("next_max_id", None)

        return {
            "status": True,
            "data": {
                "posts": posts,
                "count": len(posts),
                "next_max_id": next_max_id,
                "has_more": next_max_id is not None
            },
            "message": f"Retrieved {len(posts)} posts for @{handle}"
        }
    except Exception as e:
        return {"status": False, "data": None, "message": f"Error fetching Instagram posts: {str(e)}"}


def instagram_get_reels(request_data):
    import json
    import urllib.request
    import urllib.error
    import urllib.parse
    import time
    BASE_URL = "https://api.sociavault.com/v1"

    def _request(endpoint, params=None, api_key=None):
        url = f"{BASE_URL}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in clean.items())
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "MachinaSports/1.0 (+https://machina.gg)")
        if api_key:
            req.add_header("X-API-Key", api_key)
        # Retry-with-backoff: SociaVault's scrape endpoints are flaky under
        # sustained load (intermittent 404 "Account doesn't exist", empty/unknown
        # errors, transient 5xx/429). Retry those; never retry 400/401.
        last_err = None
        for _attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = json.loads(resp.read().decode())
                if isinstance(raw, dict) and "success" in raw and "credits_used" in raw:
                    if not raw.get("success"):
                        return {"error": True, "message": raw.get("message", "API returned success=false")}
                    return raw.get("data", raw)
                return raw
            except urllib.error.HTTPError as e:
                body = e.read().decode() if e.fp else ""
                last_err = {"error": True, "status_code": e.code, "message": body}
                if e.code in (400, 401):
                    return last_err
            except Exception as e:
                last_err = {"error": True, "message": str(e)}
            if _attempt < 2:
                time.sleep(1.5 * (2 ** _attempt))
        return last_err

    def _check_error(response):
        if isinstance(response, dict) and response.get("error"):
            status_code = response.get("status_code", "unknown")
            if status_code == 401:
                return {"status": False, "data": None, "message": "Invalid API key. Please check your SociaVault-API-Key secret."}
            if status_code == 402:
                return {"status": False, "data": None, "message": "Insufficient credits. Please top up your SociaVault account."}
            return {"status": False, "data": None, "message": f"API error ({status_code}): {response.get('message', '')}"}
        return None

    def _normalize_reel(item):
        caption_text = ""
        caption = item.get("caption", {})
        if isinstance(caption, dict):
            caption_text = caption.get("text", "")
        elif isinstance(caption, str):
            caption_text = caption
        return {
            "id": item.get("id", ""),
            "shortcode": item.get("code", item.get("shortcode", "")),
            "media_type": item.get("media_type", 0),
            "taken_at": item.get("taken_at", ""),
            "caption": caption_text,
            "play_count": item.get("play_count", 0),
            "comment_count": item.get("comment_count", 0),
            "like_count": item.get("like_count", 0),
            "image_url": _sv_first_image_url(item),
            "video_url": item.get("video_url", ""),
        }

    try:
        headers = request_data.get("headers", {})
        params = request_data.get("params", {})
        api_key = headers.get("api_key", "")
        if not api_key:
            return {"status": False, "data": None, "message": "API key is required. Set the SociaVault-API-Key secret."}

        raw_handle = params.get("handle", "")
        handle = str(raw_handle).strip() if raw_handle else ""
        if not handle or handle in ("[]", "None"):
            return {"status": False, "data": None, "message": "Parameter 'handle' is required (Instagram username)."}

        query = {"handle": handle}
        if params.get("user_id"):
            query["user_id"] = params["user_id"]
        if params.get("max_id"):
            query["max_id"] = params["max_id"]

        response = _request("/scrape/instagram/reels", params=query, api_key=api_key)

        err = _check_error(response)
        if err:
            return err

        data = response if isinstance(response, dict) else {}
        # Unwrap inner envelope if present (scrape endpoints return {success, data: {actual_data}})
        if isinstance(data.get("data"), (dict, list)):
            data = data.get("data", data)
        items = data.get("items", data.get("reels", []))
        if not isinstance(items, list):
            items = []

        reels = [_normalize_reel(item) for item in items]
        max_id = data.get("max_id", data.get("paging_info", {}).get("max_id", None))

        return {
            "status": True,
            "data": {
                "reels": reels,
                "count": len(reels),
                "max_id": max_id,
                "has_more": max_id is not None
            },
            "message": f"Retrieved {len(reels)} reels for @{handle}"
        }
    except Exception as e:
        return {"status": False, "data": None, "message": f"Error fetching Instagram reels: {str(e)}"}


def instagram_get_post_info(request_data):
    import json
    import urllib.request
    import urllib.error
    import urllib.parse
    import time
    BASE_URL = "https://api.sociavault.com/v1"

    def _request(endpoint, params=None, api_key=None):
        url = f"{BASE_URL}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in clean.items())
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "MachinaSports/1.0 (+https://machina.gg)")
        if api_key:
            req.add_header("X-API-Key", api_key)
        # Retry-with-backoff: SociaVault's scrape endpoints are flaky under
        # sustained load (intermittent 404 "Account doesn't exist", empty/unknown
        # errors, transient 5xx/429). Retry those; never retry 400/401.
        last_err = None
        for _attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = json.loads(resp.read().decode())
                if isinstance(raw, dict) and "success" in raw and "credits_used" in raw:
                    if not raw.get("success"):
                        return {"error": True, "message": raw.get("message", "API returned success=false")}
                    return raw.get("data", raw)
                return raw
            except urllib.error.HTTPError as e:
                body = e.read().decode() if e.fp else ""
                last_err = {"error": True, "status_code": e.code, "message": body}
                if e.code in (400, 401):
                    return last_err
            except Exception as e:
                last_err = {"error": True, "message": str(e)}
            if _attempt < 2:
                time.sleep(1.5 * (2 ** _attempt))
        return last_err

    def _check_error(response):
        if isinstance(response, dict) and response.get("error"):
            status_code = response.get("status_code", "unknown")
            if status_code == 401:
                return {"status": False, "data": None, "message": "Invalid API key. Please check your SociaVault-API-Key secret."}
            if status_code == 402:
                return {"status": False, "data": None, "message": "Insufficient credits. Please top up your SociaVault account."}
            return {"status": False, "data": None, "message": f"API error ({status_code}): {response.get('message', '')}"}
        return None

    try:
        headers = request_data.get("headers", {})
        params = request_data.get("params", {})
        api_key = headers.get("api_key", "")
        if not api_key:
            return {"status": False, "data": None, "message": "API key is required. Set the SociaVault-API-Key secret."}

        url = params.get("url", "")
        if not url:
            return {"status": False, "data": None, "message": "Parameter 'url' is required (full Instagram post/reel URL)."}

        response = _request("/scrape/instagram/post-info", params={"url": url}, api_key=api_key)

        err = _check_error(response)
        if err:
            return err

        data = response if isinstance(response, dict) else {}
        media = data.get("xdt_shortcode_media", data)

        caption_text = ""
        caption_edges = media.get("edge_media_to_caption", {}).get("edges", [])
        if caption_edges:
            caption_text = caption_edges[0].get("node", {}).get("text", "")

        owner = media.get("owner", {})

        post_info = {
            "shortcode": media.get("shortcode", ""),
            "caption": caption_text,
            "play_count": media.get("video_play_count", media.get("play_count", 0)),
            "like_count": media.get("edge_media_preview_like", {}).get("count", 0),
            "comment_count": media.get("edge_media_to_parent_comment", {}).get("count", media.get("edge_media_to_comment", {}).get("count", 0)),
            "owner_username": owner.get("username", ""),
            "owner_id": owner.get("id", ""),
            "is_video": media.get("is_video", False),
            "taken_at": media.get("taken_at_timestamp", ""),
            "display_url": media.get("display_url", ""),
            "video_url": media.get("video_url", ""),
        }

        return {
            "status": True,
            "data": post_info,
            "message": f"Post info retrieved for shortcode {post_info.get('shortcode', 'unknown')}"
        }
    except Exception as e:
        return {"status": False, "data": None, "message": f"Error fetching Instagram post info: {str(e)}"}


def instagram_get_comments(request_data):
    import json
    import urllib.request
    import urllib.error
    import urllib.parse
    import time
    BASE_URL = "https://api.sociavault.com/v1"

    def _request(endpoint, params=None, api_key=None):
        url = f"{BASE_URL}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in clean.items())
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "MachinaSports/1.0 (+https://machina.gg)")
        if api_key:
            req.add_header("X-API-Key", api_key)
        # Retry-with-backoff: SociaVault's scrape endpoints are flaky under
        # sustained load (intermittent 404 "Account doesn't exist", empty/unknown
        # errors, transient 5xx/429). Retry those; never retry 400/401.
        last_err = None
        for _attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = json.loads(resp.read().decode())
                if isinstance(raw, dict) and "success" in raw and "credits_used" in raw:
                    if not raw.get("success"):
                        return {"error": True, "message": raw.get("message", "API returned success=false")}
                    return raw.get("data", raw)
                return raw
            except urllib.error.HTTPError as e:
                body = e.read().decode() if e.fp else ""
                last_err = {"error": True, "status_code": e.code, "message": body}
                if e.code in (400, 401):
                    return last_err
            except Exception as e:
                last_err = {"error": True, "message": str(e)}
            if _attempt < 2:
                time.sleep(1.5 * (2 ** _attempt))
        return last_err

    def _check_error(response):
        if isinstance(response, dict) and response.get("error"):
            status_code = response.get("status_code", "unknown")
            if status_code == 401:
                return {"status": False, "data": None, "message": "Invalid API key. Please check your SociaVault-API-Key secret."}
            if status_code == 402:
                return {"status": False, "data": None, "message": "Insufficient credits. Please top up your SociaVault account."}
            return {"status": False, "data": None, "message": f"API error ({status_code}): {response.get('message', '')}"}
        return None

    def _normalize_comment(item):
        user = item.get("user", {})
        return {
            "id": item.get("pk", item.get("id", "")),
            "text": item.get("text", ""),
            "created_at": item.get("created_at", ""),
            "username": user.get("username", item.get("username", "")),
            "user_id": user.get("pk", user.get("id", "")),
            "like_count": item.get("comment_like_count", item.get("like_count", 0)),
        }

    try:
        headers = request_data.get("headers", {})
        params = request_data.get("params", {})
        api_key = headers.get("api_key", "")
        if not api_key:
            return {"status": False, "data": None, "message": "API key is required. Set the SociaVault-API-Key secret."}

        url = params.get("url", "")
        if not url:
            return {"status": False, "data": None, "message": "Parameter 'url' is required (full Instagram post/reel URL)."}

        query = {"url": url}
        if params.get("cursor"):
            query["cursor"] = params["cursor"]

        response = _request("/scrape/instagram/comments", params=query, api_key=api_key)

        err = _check_error(response)
        if err:
            return err

        data = response if isinstance(response, dict) else {}
        # Unwrap inner envelope if present (scrape endpoints return {success, data: {actual_data}})
        if isinstance(data.get("data"), (dict, list)):
            data = data.get("data", data)
        items = data.get("comments", data.get("items", []))
        if not isinstance(items, list):
            items = []

        comments = [_normalize_comment(item) for item in items]
        cursor = data.get("next_min_id", data.get("cursor", None))

        return {
            "status": True,
            "data": {
                "comments": comments,
                "count": len(comments),
                "cursor": cursor,
                "has_more": cursor is not None
            },
            "message": f"Retrieved {len(comments)} comments"
        }
    except Exception as e:
        return {"status": False, "data": None, "message": f"Error fetching Instagram comments: {str(e)}"}


def instagram_get_highlights(request_data):
    import json
    import urllib.request
    import urllib.error
    import urllib.parse
    import time
    BASE_URL = "https://api.sociavault.com/v1"

    def _request(endpoint, params=None, api_key=None):
        url = f"{BASE_URL}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in clean.items())
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "MachinaSports/1.0 (+https://machina.gg)")
        if api_key:
            req.add_header("X-API-Key", api_key)
        # Retry-with-backoff: SociaVault's scrape endpoints are flaky under
        # sustained load (intermittent 404 "Account doesn't exist", empty/unknown
        # errors, transient 5xx/429). Retry those; never retry 400/401.
        last_err = None
        for _attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = json.loads(resp.read().decode())
                if isinstance(raw, dict) and "success" in raw and "credits_used" in raw:
                    if not raw.get("success"):
                        return {"error": True, "message": raw.get("message", "API returned success=false")}
                    return raw.get("data", raw)
                return raw
            except urllib.error.HTTPError as e:
                body = e.read().decode() if e.fp else ""
                last_err = {"error": True, "status_code": e.code, "message": body}
                if e.code in (400, 401):
                    return last_err
            except Exception as e:
                last_err = {"error": True, "message": str(e)}
            if _attempt < 2:
                time.sleep(1.5 * (2 ** _attempt))
        return last_err

    def _check_error(response):
        if isinstance(response, dict) and response.get("error"):
            status_code = response.get("status_code", "unknown")
            if status_code == 401:
                return {"status": False, "data": None, "message": "Invalid API key. Please check your SociaVault-API-Key secret."}
            if status_code == 402:
                return {"status": False, "data": None, "message": "Insufficient credits. Please top up your SociaVault account."}
            return {"status": False, "data": None, "message": f"API error ({status_code}): {response.get('message', '')}"}
        return None

    def _normalize_highlight(item):
        return {
            "id": item.get("id", item.get("pk", "")),
            "title": item.get("title", ""),
            "cover_url": item.get("cover_media", {}).get("cropped_image_version", {}).get("url", "") if isinstance(item.get("cover_media"), dict) else item.get("cover_url", ""),
            "media_count": item.get("media_count", 0),
        }

    try:
        headers = request_data.get("headers", {})
        params = request_data.get("params", {})
        api_key = headers.get("api_key", "")
        if not api_key:
            return {"status": False, "data": None, "message": "API key is required. Set the SociaVault-API-Key secret."}

        raw_handle = params.get("handle", "")
        handle = str(raw_handle).strip() if raw_handle else ""
        if not handle or handle in ("[]", "None"):
            return {"status": False, "data": None, "message": "Parameter 'handle' is required (Instagram username)."}

        query = {"handle": handle}
        if params.get("user_id"):
            query["user_id"] = params["user_id"]

        response = _request("/scrape/instagram/highlights", params=query, api_key=api_key)

        err = _check_error(response)
        if err:
            return err

        data = response if isinstance(response, dict) else {}
        # Unwrap inner envelope if present (scrape endpoints return {success, data: {actual_data}})
        if isinstance(data.get("data"), (dict, list)):
            data = data.get("data", data)
        items = data.get("highlights", data.get("items", []))
        if not isinstance(items, list):
            items = []

        highlights = [_normalize_highlight(item) for item in items]

        return {
            "status": True,
            "data": {
                "highlights": highlights,
                "count": len(highlights)
            },
            "message": f"Retrieved {len(highlights)} highlights for @{handle}"
        }
    except Exception as e:
        return {"status": False, "data": None, "message": f"Error fetching Instagram highlights: {str(e)}"}


def instagram_get_transcript(request_data):
    import json
    import urllib.request
    import urllib.error
    import urllib.parse
    import time
    BASE_URL = "https://api.sociavault.com/v1"

    def _request(endpoint, params=None, api_key=None):
        url = f"{BASE_URL}{endpoint}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in clean.items())
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "MachinaSports/1.0 (+https://machina.gg)")
        if api_key:
            req.add_header("X-API-Key", api_key)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = json.loads(resp.read().decode())
            if isinstance(raw, dict) and "success" in raw and "credits_used" in raw:
                if not raw.get("success"):
                    return {"error": True, "message": raw.get("message", "API returned success=false")}
                return raw.get("data", raw)
            return raw
        except urllib.error.HTTPError as e:
            body = e.read().decode() if e.fp else ""
            return {"error": True, "status_code": e.code, "message": body}
        except Exception as e:
            return {"error": True, "message": str(e)}

    def _check_error(response):
        if isinstance(response, dict) and response.get("error"):
            status_code = response.get("status_code", "unknown")
            if status_code == 401:
                return {"status": False, "data": None, "message": "Invalid API key. Please check your SociaVault-API-Key secret."}
            if status_code == 402:
                return {"status": False, "data": None, "message": "Insufficient credits. Please top up your SociaVault account."}
            return {"status": False, "data": None, "message": f"API error ({status_code}): {response.get('message', '')}"}
        return None

    try:
        headers = request_data.get("headers", {})
        params = request_data.get("params", {})
        api_key = headers.get("api_key", "")
        if not api_key:
            return {"status": False, "data": None, "message": "API key is required. Set the SociaVault-API-Key secret."}

        url = params.get("url", "")
        if not url:
            return {"status": False, "data": None, "message": "Parameter 'url' is required (full Instagram video/reel URL)."}

        response = _request("/scrape/instagram/transcript", params={"url": url}, api_key=api_key)

        err = _check_error(response)
        if err:
            return err

        data = response if isinstance(response, dict) else {}
        # Unwrap inner envelope if present (scrape endpoints return {success, data: {actual_data}})
        if isinstance(data.get("data"), (dict, list)):
            data = data.get("data", data)
        items = data.get("transcripts", data.get("items", []))
        if not isinstance(items, list):
            if isinstance(data, dict) and data.get("text"):
                items = [data]
            else:
                items = []

        transcripts = []
        for item in items:
            transcripts.append({
                "id": item.get("id", ""),
                "shortcode": item.get("shortcode", item.get("code", "")),
                "text": item.get("text", item.get("transcript", "")),
            })

        return {
            "status": True,
            "data": {
                "transcripts": transcripts,
                "count": len(transcripts)
            },
            "message": f"Retrieved {len(transcripts)} transcript(s)"
        }
    except Exception as e:
        return {"status": False, "data": None, "message": f"Error fetching Instagram transcript: {str(e)}"}
