package com.lordinvesting.alerts;

import com.getcapacitor.Bridge;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginHandle;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

/** The page hands the widgets the member's holdings, and hears which section a tap on a widget asked for. */
@CapacitorPlugin(name = "LordWidget")
public class LordWidgetPlugin extends Plugin {
    @PluginMethod
    public void setPortfolio(PluginCall call) {
        String json = call.getString("json");
        if (json == null || json.length() > 60000) { call.reject("json"); return; }
        WidgetData.savePortfolio(getContext(), json);
        WidgetRender.updateAll(getContext());
        WidgetData.fetchInApp(getContext(), 0);
        call.resolve();
    }

    static void open(Bridge bridge, String tab) {
        PluginHandle h = bridge == null ? null : bridge.getPlugin("LordWidget");
        if (h != null) ((LordWidgetPlugin) h.getInstance()).notifyListeners("open", new JSObject().put("tab", tab), true);
    }
}
