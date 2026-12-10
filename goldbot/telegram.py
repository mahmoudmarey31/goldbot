"""Minimal Telegram Bot API client (stdlib only)."""
import json
import time
import urllib.error
import urllib.request


class Telegram:
    def __init__(self, token, api="https://api.telegram.org"):
        self.token = token
        self.api = api.rstrip("/")

    def _url(self, method):
        return "%s/bot%s/%s" % (self.api, self.token, method)

    def call(self, method, params=None, files=None, timeout=45):
        params = params or {}
        try:
            if files:
                body, ctype = self._multipart(params, files)
                req = urllib.request.Request(self._url(method), data=body,
                                             headers={"Content-Type": ctype})
            else:
                data = json.dumps(params).encode("utf-8")
                req = urllib.request.Request(self._url(method), data=data,
                                             headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:400]
            return {"ok": False, "error": "HTTP %s: %s" % (exc.code, detail)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)}

    @staticmethod
    def _multipart(fields, files):
        boundary = "----goldbot%s" % int(time.time() * 1000)
        chunks = []
        for key, value in fields.items():
            chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                           % (boundary, key, value)).encode("utf-8"))
        for key, (filename, payload, mime) in files.items():
            chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                           "Content-Type: %s\r\n\r\n" % (boundary, key, filename, mime)).encode("utf-8"))
            chunks.append(payload)
            chunks.append(b"\r\n")
        chunks.append(("--%s--\r\n" % boundary).encode("utf-8"))
        return b"".join(chunks), "multipart/form-data; boundary=%s" % boundary

    def get_me(self):
        return self.call("getMe")

    def get_updates(self, offset=None, timeout=25):
        params = {"timeout": timeout}
        if offset:
            params["offset"] = offset
        return self.call("getUpdates", params, timeout=timeout + 15)

    def send_message(self, chat_id, text, reply_markup=None):
        params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if reply_markup:
            params["reply_markup"] = json.dumps(reply_markup)
        return self.call("sendMessage", params)

    def send_photo(self, chat_id, path, caption=""):
        with open(path, "rb") as fh:
            payload = fh.read()
        fields = {"chat_id": str(chat_id)}
        if caption:
            fields["caption"] = caption[:1024]
        return self.call("sendPhoto", fields,
                         {"photo": (path.split("/")[-1], payload, "image/png")}, timeout=90)

    def answer_callback(self, callback_id, text=""):
        return self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    def get_file_path(self, file_id):
        res = self.call("getFile", {"file_id": file_id})
        if not res.get("ok"):
            return None
        return res["result"].get("file_path")

    def download_file(self, file_path, out):
        url = "%s/file/bot%s/%s" % (self.api, self.token, file_path)
        with urllib.request.urlopen(url, timeout=60) as resp:
            data = resp.read()
        with open(out, "wb") as fh:
            fh.write(data)
        return out
