package com.panamerica.rcsmedia;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Base64;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;

final class Uploader {
    static final class Image {
        final byte[] bytes;
        final String type;
        Image(byte[] bytes, String type) { this.bytes = bytes; this.type = type; }
    }

    private Uploader() {}

    static String iso(long ms) {
        SimpleDateFormat f = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        f.setTimeZone(TimeZone.getTimeZone("UTC"));
        return f.format(new Date(ms));
    }

    static byte[] readAll(InputStream in, int max) throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        int n;
        while ((n = in.read(buf)) > 0) {
            out.write(buf, 0, n);
            if (out.size() > max) throw new IllegalStateException("image too large");
        }
        return out.toByteArray();
    }

    /** Builds and posts one rcs_media payload. Returns the HTTP status, or -1 on error. */
    static int send(Context ctx, String sender, String text, long postedAt, String key, List<Image> images) {
        try {
            JSONObject o = new JSONObject();
            o.put("kind", "rcs_media");
            o.put("package", "com.google.android.apps.messaging");
            o.put("sender", sender == null ? JSONObject.NULL : sender);
            o.put("text", text == null ? JSONObject.NULL : text);
            o.put("posted_at", iso(postedAt));
            o.put("notification_key", key == null ? JSONObject.NULL : key);
            JSONArray arr = new JSONArray();
            for (Image im : images) {
                JSONObject a = new JSONObject();
                a.put("content_type", im.type == null ? JSONObject.NULL : im.type);
                a.put("data", Base64.encodeToString(im.bytes, Base64.NO_WRAP));
                arr.put(a);
            }
            o.put("attachments", arr);
            return post(ctx, o.toString());
        } catch (Exception e) {
            log(ctx, "upload error: " + e.getClass().getSimpleName());
            return -1;
        }
    }

    /** Posts a 1x1 PNG so the relay path can be checked from the phone. */
    static String sendTest(Context ctx) {
        byte[] png = Base64.decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", Base64.DEFAULT);
        List<Image> imgs = new ArrayList<>();
        imgs.add(new Image(png, "image/png"));
        int code = send(ctx, "904 Photo Relay test", "test upload", System.currentTimeMillis(), "test-" + System.currentTimeMillis(), imgs);
        return "Test upload HTTP " + code;
    }

    private static int post(Context ctx, String body) throws Exception {
        SharedPreferences p = ctx.getSharedPreferences(MainActivity.PREFS, Context.MODE_PRIVATE);
        String url = p.getString("url", "");
        String token = p.getString("token", "");
        if (url.isEmpty() || token.isEmpty()) {
            log(ctx, "not configured");
            return -1;
        }
        int last = -1;
        for (int attempt = 1; attempt <= 3; attempt++) {
            HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
            try {
                c.setConnectTimeout(15000);
                c.setReadTimeout(30000);
                c.setRequestMethod("POST");
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                c.setRequestProperty("Authorization", "Bearer " + token);
                byte[] data = body.getBytes(StandardCharsets.UTF_8);
                try (OutputStream out = c.getOutputStream()) { out.write(data); }
                last = c.getResponseCode();
                if (last >= 200 && last < 300) {
                    log(ctx, "upload ok HTTP " + last);
                    return last;
                }
                if (last < 500 && last != 429) {
                    log(ctx, "upload refused HTTP " + last);
                    return last;
                }
            } catch (Exception e) {
                log(ctx, "upload failed: " + e.getClass().getSimpleName());
            } finally {
                c.disconnect();
            }
            Thread.sleep(2000L * attempt);
        }
        return last;
    }

    static synchronized void log(Context ctx, String line) {
        SharedPreferences p = ctx.getSharedPreferences(MainActivity.PREFS, Context.MODE_PRIVATE);
        String old = p.getString("log", "");
        String entry = iso(System.currentTimeMillis()) + " " + line;
        String all = entry + "\n" + old;
        String[] lines = all.split("\n");
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < Math.min(lines.length, 20); i++) sb.append(lines[i]).append("\n");
        p.edit().putString("log", sb.toString()).apply();
    }
}
