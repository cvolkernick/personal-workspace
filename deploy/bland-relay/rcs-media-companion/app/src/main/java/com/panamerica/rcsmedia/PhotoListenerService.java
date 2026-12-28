package com.panamerica.rcsmedia;

import android.app.Notification;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Bundle;
import android.os.Parcelable;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Watches Google Messages notifications and uploads image attachments.
 * Reads MessagingStyle message data URIs (image messages) and big-picture images.
 */
public class PhotoListenerService extends NotificationListenerService {
    private static final String MESSAGES = "com.google.android.apps.messaging";
    private static final int MAX_BYTES = 12 * 1024 * 1024;
    private final Map<String, Boolean> seen = new LinkedHashMap<String, Boolean>(64, 0.75f, true) {
        @Override
        protected boolean removeEldestEntry(Map.Entry<String, Boolean> e) { return size() > 200; }
    };

    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        if (sbn == null || !MESSAGES.equals(sbn.getPackageName())) return;
        Notification n = sbn.getNotification();
        if ((n.flags & Notification.FLAG_GROUP_SUMMARY) != 0) return;
        Bundle extras = n.extras;
        if (extras == null) return;

        final List<Uploader.Image> images = new ArrayList<>();
        StringBuilder notes = new StringBuilder();

        Parcelable[] msgs = extras.getParcelableArray(Notification.EXTRA_MESSAGES);
        if (msgs != null) {
            for (Parcelable p : msgs) {
                if (!(p instanceof Bundle)) continue;
                Bundle b = (Bundle) p;
                String type = b.getString("type");
                Uri uri = b.getParcelable("uri");
                if (uri == null || type == null || !type.startsWith("image/")) continue;
                try (InputStream in = getContentResolver().openInputStream(uri)) {
                    if (in != null) images.add(new Uploader.Image(Uploader.readAll(in, MAX_BYTES), type));
                } catch (Exception e) {
                    notes.append(" uri ").append(e.getClass().getSimpleName());
                }
            }
        }

        if (images.isEmpty()) {
            Bitmap pic = null;
            try { pic = extras.getParcelable(Notification.EXTRA_PICTURE); } catch (Exception ignored) { }
            if (pic != null) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                pic.compress(Bitmap.CompressFormat.JPEG, 92, out);
                images.add(new Uploader.Image(out.toByteArray(), "image/jpeg"));
            }
        }

        CharSequence titleCs = extras.getCharSequence(Notification.EXTRA_TITLE);
        CharSequence textCs = extras.getCharSequence(Notification.EXTRA_TEXT);
        String title = titleCs == null ? null : titleCs.toString();
        String text = textCs == null ? null : textCs.toString();

        if (images.isEmpty()) {
            String lower = text == null ? "" : text.toLowerCase();
            if (lower.equals("image") || lower.contains("photo") || lower.contains("picture")) {
                Uploader.log(this, "image notification without readable image data; messages="
                        + (msgs == null ? 0 : msgs.length) + notes);
            }
            return;
        }

        StringBuilder id = new StringBuilder(sbn.getKey());
        for (Uploader.Image im : images) id.append(':').append(java.util.Arrays.hashCode(im.bytes));
        synchronized (seen) {
            if (seen.containsKey(id.toString())) return;
            seen.put(id.toString(), Boolean.TRUE);
        }
        final String sender = title;
        final String body = text;
        final long posted = sbn.getPostTime();
        final String key = sbn.getKey();
        new Thread(() -> {
            int code = Uploader.send(getApplicationContext(), sender, body, posted, key, images);
            Uploader.log(getApplicationContext(), "photo notification: " + images.size() + " image(s), HTTP " + code);
        }).start();
    }
}
