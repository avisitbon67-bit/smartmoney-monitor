package com.lordinvesting.alerts;

import android.content.Intent;
import android.os.Bundle;
import android.webkit.WebView;
import androidx.activity.OnBackPressedCallback;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle state) {
        registerPlugin(LordWidgetPlugin.class);
        super.onCreate(state);
        // the phone's back button: to the screen before it inside the app (each screen is an entry in the page's history).
        // From the first screen the app goes to the background, open, instead of being closed.
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                WebView w = getBridge() == null ? null : getBridge().getWebView();
                if (w != null && w.canGoBack()) w.goBack(); else moveTaskToBack(true);
            }
        });
        if (state == null) openTab(getIntent());
    }

    @Override
    public void onResume() {
        super.onResume();
        WidgetData.fetchInApp(this, 3 * 60000L);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        openTab(intent);
    }

    /** A tap on a widget names the section to open; the page gets it as soon as it listens. */
    private void openTab(Intent i) {
        String tab = i == null ? null : i.getStringExtra(WidgetRender.EXTRA_TAB);
        if (tab != null) LordWidgetPlugin.open(getBridge(), tab);
    }
}
