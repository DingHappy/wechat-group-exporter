package io.github.groupchat.exportime;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.inputmethodservice.InputMethodService;
import android.util.Base64;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;
import java.nio.charset.StandardCharsets;

public final class ExportIme extends InputMethodService {
    private static final String ACTION = "io.github.groupchat.exportime.INSERT";
    private final BroadcastReceiver commands = new BroadcastReceiver() {
        @Override public void onReceive(Context context, Intent intent) {
            if (!ACTION.equals(intent.getAction()) || !isOrderedBroadcast()) return;
            EditorInfo editor = getCurrentInputEditorInfo();
            InputConnection connection = getCurrentInputConnection();
            String payload = intent.getStringExtra("payload");
            if (editor == null || !"com.tencent.mm".equals(editor.packageName)
                    || connection == null || payload == null || payload.length() > 4096) return;
            try {
                String name = new String(Base64.decode(payload, Base64.DEFAULT), StandardCharsets.UTF_8);
                if (!name.isBlank() && name.codePoints().noneMatch(Character::isISOControl)
                        && connection.commitText(name, 1)) setResultCode(1);
            } catch (IllegalArgumentException ignored) {
                // Reject malformed input without logging the group name.
            }
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        registerReceiver(commands, new IntentFilter(ACTION), "android.permission.DUMP", null,
                Context.RECEIVER_EXPORTED);
    }

    @Override public void onDestroy() {
        unregisterReceiver(commands);
        super.onDestroy();
    }
}
