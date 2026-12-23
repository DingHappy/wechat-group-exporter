package io.github.groupchat.exportime;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.inputmethodservice.InputMethodService;
import android.os.Build;
import android.util.Base64;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;
import java.nio.charset.StandardCharsets;

public final class ExportIme extends InputMethodService {
    private static final String ACTION = "io.github.groupchat.exportime.INSERT";

    // Avoid String.isBlank, which is not available on Android 8.
    private static boolean validName(String name) {
        boolean visible = false;
        for (int i = 0; i < name.length(); i++) {
            char c = name.charAt(i);
            if (Character.isISOControl(c)) return false;
            if (!Character.isWhitespace(c) && !Character.isSpaceChar(c)) visible = true;
        }
        return visible;
    }

    private final BroadcastReceiver commands = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) {
            if (!ACTION.equals(intent.getAction()) || !isOrderedBroadcast()) return;
            EditorInfo editor = getCurrentInputEditorInfo();
            InputConnection connection = getCurrentInputConnection();
            String payload = intent.getStringExtra("payload");
            if (editor == null || !"com.tencent.mm".equals(editor.packageName)
                    || (editor.imeOptions & EditorInfo.IME_MASK_ACTION) != EditorInfo.IME_ACTION_SEARCH
                    || connection == null || payload == null || payload.length() > 4096) return;
            try {
                String name = new String(Base64.decode(payload, Base64.DEFAULT), StandardCharsets.UTF_8);
                if (validName(name) && connection.commitText(name, 1)) setResultCode(1);
            } catch (IllegalArgumentException ignored) {
                // Reject malformed input without logging the group name.
            }
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        IntentFilter filter = new IntentFilter(ACTION);
        // Both overloads require the sender to hold DUMP (the authorized ADB shell).
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(commands, filter, "android.permission.DUMP", null,
                    Context.RECEIVER_EXPORTED);
        } else {
            registerReceiver(commands, filter, "android.permission.DUMP", null);
        }
    }

    @Override public void onDestroy() {
        unregisterReceiver(commands);
        super.onDestroy();
    }
}
