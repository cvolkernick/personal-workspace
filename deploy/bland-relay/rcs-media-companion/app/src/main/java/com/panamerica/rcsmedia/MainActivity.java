package com.panamerica.rcsmedia;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.provider.Settings;
import android.text.InputType;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

/** Settings screen: relay URL, token, and a test upload. Values stay in app-private prefs. */
public class MainActivity extends Activity {
    static final String PREFS = "cfg";
    private EditText url;
    private EditText token;
    private TextView status;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        SharedPreferences p = getSharedPreferences(PREFS, MODE_PRIVATE);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (16 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, pad, pad, pad);

        TextView help = new TextView(this);
        help.setText("904 Photo Relay uploads photos from Google Messages notifications to the Pi relay. "
                + "Grant notification access, paste the relay RCS URL and token, save, then send a test.");
        box.addView(help);

        url = new EditText(this);
        url.setHint("Relay RCS URL (https://...:8443/<RCS_HOOK_PATH>)");
        url.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        url.setText(p.getString("url", ""));
        box.addView(url);

        token = new EditText(this);
        token.setHint("RCS_HOOK_TOKEN");
        token.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        token.setText(p.getString("token", ""));
        box.addView(token);

        Button save = new Button(this);
        save.setText("Save");
        save.setOnClickListener(v -> {
            p.edit().putString("url", url.getText().toString().trim())
                    .putString("token", token.getText().toString().trim()).apply();
            refresh("Saved.");
        });
        box.addView(save);

        Button access = new Button(this);
        access.setText("Open notification access settings");
        access.setOnClickListener(v -> startActivity(new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)));
        box.addView(access);

        Button test = new Button(this);
        test.setText("Send test upload");
        test.setOnClickListener(v -> {
            refresh("Sending test...");
            new Thread(() -> {
                String result = Uploader.sendTest(getApplicationContext());
                runOnUiThread(() -> refresh(result));
            }).start();
        });
        box.addView(test);

        status = new TextView(this);
        box.addView(status);

        ScrollView sv = new ScrollView(this);
        sv.addView(box);
        setContentView(sv);
    }

    @Override
    protected void onResume() {
        super.onResume();
        refresh(null);
    }

    private void refresh(String note) {
        String enabled = Settings.Secure.getString(getContentResolver(), "enabled_notification_listeners");
        boolean access = enabled != null && enabled.contains(getPackageName());
        String log = getSharedPreferences(PREFS, MODE_PRIVATE).getString("log", "(no uploads yet)");
        status.setText((note == null ? "" : note + "\n\n") + "Notification access: " + (access ? "granted" : "NOT granted")
                + "\n\nRecent activity:\n" + log);
    }
}
