package org.notesdesk.mobile;

import android.content.*;
import java.net.*;
import java.util.*;
import org.json.*;

/** Only roots explicitly chosen by the owner; no credentials, query string or document identifier. */
final class Endpoint {

  static String root(String input) {
    String value = input.trim();
    if (value.isEmpty() || value.length() > 400 || value.contains("\\")) throw new IllegalArgumentException();
    if (!value.contains("://")) value = "https://" + value;
    URI uri = URI.create(value);
    String host = uri.getHost(), path = uri.getRawPath();
    if (
      !"https".equalsIgnoreCase(uri.getScheme()) ||
      host == null ||
      !host.matches("[A-Za-z0-9.-]+\\.[A-Za-z]{2,63}") ||
      host.endsWith(".localhost") ||
      uri.getUserInfo() != null ||
      (uri.getPort() != -1 && uri.getPort() != 443)
    ) throw new IllegalArgumentException();
    if (
      uri.getRawQuery() != null || uri.getRawFragment() != null || path == null
    ) throw new IllegalArgumentException();
    path = path.replaceFirst("/index\\.html$", "").replaceFirst("/$", "");
    if (!path.matches("(?:/[A-Za-z0-9_-]{1,64}){0,4}")) throw new IllegalArgumentException();
    return "https://" + host.toLowerCase(Locale.ROOT) + path;
  }

  static String detail(String server, String id, boolean study) {
    return root(server) + "/?nav=" + (study ? "study" : "transcript") + "&id=" + NotesApi.key(id);
  }

  static String selected(Context c) {
    String value = prefs(c).getString("root", "");
    try {
      return root(value);
    } catch (Exception ignored) {
      return "";
    }
  }

  static SharedPreferences prefs(Context c) {
    return c.getSharedPreferences("notes_server", Context.MODE_PRIVATE);
  }

  static JSONObject check(String server, NotesApi.Transport transport) throws Exception {
    JSONObject r = transport.send("GET", "health", null);
    if (r.has("error")) return r;
    String path = URI.create(server).getPath();
    if (
      !r.has("base_path") || !path.equals(r.optString("base_path").replaceFirst("/$", ""))
    ) return NotesApi.problem("wrongServer");
    // Confirm the client contract without retrieving any notes, keys or account state.
    JSONObject formats = transport.send("GET", "templates", null);
    if (formats.has("error")) return formats;
    if (formats.optJSONObject("templates") == null) return NotesApi.problem("wrongServer");
    return new JSONObject().put("ok", true);
  }
}
