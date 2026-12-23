package com.lordinvesting.alerts;

import android.content.Intent;
import android.os.Bundle;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle state) {
        registerPlugin(LordWidgetPlugin.class);
        super.onCreate(state);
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
