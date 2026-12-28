# 904 Photo Relay (RCS photo companion)

Small notification-listener app for the 904 Pixel. It watches Google Messages notifications and, when one carries an image, uploads the image bytes to the Pi relay's RCS route as `kind: rcs_media`. The relay stores the photo privately and delivers it to Alexandra with the sender and text. See "904 photo capture" in `../README.md`.

Package `com.panamerica.rcsmedia`, version 1.0.0. Debug APK built on the box: `/workspace/fe211-build/dist/rcs-media-companion-1.0.0-debug.apk` (sha256 `fe33ec54f7b9d300ba4bd66d0ea9037b3e1bb11171d4708d38926e717d12cc4e`). Not yet tested on a phone: whether Google Messages grants another listener read access to the image URI has to be checked on the 904 Pixel. If the image cannot be read, the app logs "image notification without readable image data" in its Recent activity list.

Build: JDK 17, Android SDK 34, Gradle 8.7. `gradle assembleDebug` produces `app/build/outputs/apk/debug/app-debug.apk`.

The app stores the relay URL and token only in its private preferences. Nothing secret is in the source or the APK.

## Phone checklist (about 15 minutes)

MMS (about 5 minutes):
1. Open SMS Gateway for Android (SMSGate). Settings or About shows the version. It must be 1.68.0 or newer; update from the SMSGate releases page if older.
2. Settings → Inbox: leave content provider monitoring on.
3. Settings → Apps → SMS Gateway → Permissions: SMS permission allowed (includes reading SMS/MMS).
4. Leave Google Messages as the default SMS app and keep RCS chats on.

RCS companion (about 10 minutes):
1. Copy `rcs-media-companion-1.0.0-debug.apk` to the phone and open it. Allow "install unknown apps" for the file manager or browser if asked.
2. If Android blocks notification access for a sideloaded app: Settings → Apps → 904 Photo Relay → three-dot menu → Allow restricted settings.
3. In 904 Photo Relay, tap "Open notification access settings" and allow 904 Photo Relay.
4. Enter the relay RCS URL: the same URL Notification Relay Webhook already uses (prism Funnel :8443 plus the `RCS_HOOK_PATH` value in `~/.config/bland-relay/env` on the Pi). Enter the `RCS_HOOK_TOKEN` value from the same file. Tap Save.
5. Tap "Send test upload". Expect "Test upload HTTP 200". This delivers a 1x1 test PNG to Alexandra from sender "904 Photo Relay test".
6. Settings → Apps → 904 Photo Relay → Battery → Unrestricted.
7. From another phone, send one photo to 904 over RCS. Check that Alexandra receives the photo link, and look at Recent activity in the app.
