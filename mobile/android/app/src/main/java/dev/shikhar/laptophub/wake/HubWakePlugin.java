package dev.shikhar.laptophub.wake;

import android.Manifest;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.PowerManager;
import android.provider.Settings;

import androidx.core.content.ContextCompat;

import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * JS name: HubWake. Called by the hub page (js/wakebridge.js) as window.Capacitor.Plugins.HubWake.*
 * status / enable / disable / modelStatus / downloadModel / consumePending / setAssistants / askBatteryExemption.
 */
@CapacitorPlugin(
    name = "HubWake",
    permissions = {
        @Permission(alias = "mic", strings = { Manifest.permission.RECORD_AUDIO }),
        @Permission(alias = "notif", strings = { Manifest.permission.POST_NOTIFICATIONS })
    }
)
public class HubWakePlugin extends Plugin {

    private boolean micGranted() {
        return ContextCompat.checkSelfPermission(getContext(), Manifest.permission.RECORD_AUDIO)
            == PackageManager.PERMISSION_GRANTED;
    }

    /** Only Android 13+ has the notification permission; older versions always allow notifications. */
    private boolean notifGranted() {
        if (Build.VERSION.SDK_INT < 33) return true;
        return ContextCompat.checkSelfPermission(getContext(), Manifest.permission.POST_NOTIFICATIONS)
            == PackageManager.PERMISSION_GRANTED;
    }

    /** true when Android lets the app run in the background without battery limits (realme, Oppo and others stop it otherwise). */
    private boolean batteryExempt() {
        PowerManager pm = (PowerManager) getContext().getSystemService(Context.POWER_SERVICE);
        return pm != null && pm.isIgnoringBatteryOptimizations(getContext().getPackageName());
    }

    private JSObject modelObject() {
        ModelManager mm = ModelManager.get(getContext());
        JSObject o = new JSObject();
        o.put("state", mm.stateName());
        o.put("bytes", mm.bytes());
        o.put("total", mm.total());
        o.put("progress", mm.total() > 0 ? (double) mm.bytes() / (double) mm.total() : 0.0);
        o.put("error", mm.error());
        o.put("ready", mm.isReady());
        return o;
    }

    private JSObject statusObject() {
        Context c = getContext();
        JSObject o = new JSObject();
        o.put("supported", true);
        o.put("enabled", WakeState.enabled(c));
        o.put("running", WakeService.running);
        o.put("bgReply", WakeState.backgroundReply(c));
        o.put("urgentVoice", WakeState.urgentVoice(c));
        o.put("micGranted", micGranted());
        o.put("notifGranted", notifGranted());
        o.put("batteryExempt", batteryExempt());
        o.put("error", WakeState.lastError());
        o.put("notice", WakeState.notice());
        o.put("model", modelObject());
        return o;
    }

    @PluginMethod
    public void status(PluginCall call) {
        call.resolve(statusObject());
    }

    /** {enabled: bool}: answer by voice while the screen is off (default on). */
    @PluginMethod
    public void setBackgroundReply(PluginCall call) {
        WakeState.setBackgroundReply(getContext(), Boolean.TRUE.equals(call.getBoolean("enabled", true)));
        call.resolve(statusObject());
    }

    /** {enabled: bool}: speak urgent alerts and ring for call reminders while the screen is off (default on). */
    @PluginMethod
    public void setUrgentVoice(PluginCall call) {
        WakeState.setUrgentVoice(getContext(), Boolean.TRUE.equals(call.getBoolean("enabled", true)));
        call.resolve(statusObject());
    }

    @PluginMethod
    public void modelStatus(PluginCall call) {
        call.resolve(modelObject());
    }

    @PluginMethod
    public void downloadModel(PluginCall call) {
        ModelManager.get(getContext()).start();
        call.resolve(modelObject());
    }

    @PluginMethod
    public void enable(PluginCall call) {
        if (!ModelManager.get(getContext()).isReady()) {
            call.reject("Download the voice model first.");
            return;
        }
        List<String> need = new ArrayList<>();
        if (!micGranted()) need.add("mic");
        if (!notifGranted()) need.add("notif");
        if (need.isEmpty()) {
            startNow(call);
            return;
        }
        requestPermissionForAliases(need.toArray(new String[0]), call, "permissionsCallback");
    }

    @PermissionCallback
    private void permissionsCallback(PluginCall call) {
        if (!micGranted()) {
            call.reject("Microphone permission was refused. Allow it in Settings, Apps, Laptop Hub, Permissions.");
        } else if (!notifGranted()) {
            call.reject("Notification permission was refused. Android needs it to show that the microphone is on. "
                + "Allow it in Settings, Apps, Laptop Hub, Notifications.");
        } else {
            startNow(call);
        }
    }

    private void startNow(PluginCall call) {
        try {
            WakeState.setEnabled(getContext(), true);
            WakeService.start(getContext());
            call.resolve(statusObject());
        } catch (Exception e) {
            WakeState.setEnabled(getContext(), false);
            call.reject("Android would not start the listening service. Keep the app open and try again.");
        }
    }

    /**
     * Shows Android's own "Let this app run in the background?" question (one tap). If the phone has no such screen,
     * opens the battery optimisation list instead. Resolves at once; status().batteryExempt shows the result later.
     */
    @PluginMethod
    public void askBatteryExemption(PluginCall call) {
        if (batteryExempt()) {
            call.resolve(statusObject());
            return;
        }
        Context c = getContext();
        try {
            Intent ask = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:" + c.getPackageName()));
            ask.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            c.startActivity(ask);
        } catch (Exception first) {
            try {
                Intent list = new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS);
                list.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                c.startActivity(list);
            } catch (Exception second) {
                call.reject("Open Settings, Apps, Laptop Hub, Battery and choose Unrestricted.");
                return;
            }
        }
        call.resolve(statusObject());
    }

    @PluginMethod
    public void disable(PluginCall call) {
        WakeState.setEnabled(getContext(), false);
        WakeService.stop(getContext());
        call.resolve(statusObject());
    }

    /**
     * The page sends the owner's enabled assistants after reading GET /api/assistants:
     * {assistants: [{id, names: ["atlas", "atlass"]}]}. Stored on the phone; a running service rebuilds its
     * recogniser by itself. Resolves {changed}.
     */
    @PluginMethod
    public void setAssistants(PluginCall call) {
        List<WakeMatcher.Assistant> list = new ArrayList<>();
        try {
            JSONArray arr = call.getArray("assistants");
            for (int i = 0; arr != null && i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o == null) continue;
                List<String> names = new ArrayList<>();
                JSONArray na = o.optJSONArray("names");
                for (int j = 0; na != null && j < na.length(); j++) names.add(na.optString(j, ""));
                list.add(new WakeMatcher.Assistant(o.optString("id", ""), names));
            }
        } catch (Exception e) {
            call.reject("The assistants list could not be read.");
            return;
        }
        if (WakeAssistants.sanitize(list).isEmpty()) {   // never replace a good list by an empty or broken one
            call.reject("The assistants list has no usable name.");
            return;
        }
        JSObject r = new JSObject();
        r.put("changed", WakeState.setAssistants(getContext(), list));
        call.resolve(r);
    }

    /** Returns {assistant, text} once if a wake phrase was heard recently, otherwise {}. */
    @PluginMethod
    public void consumePending(PluginCall call) {
        JSObject o = new JSObject();
        String[] p = WakeState.takePending();
        if (p != null) {
            o.put("assistant", p[0]);
            o.put("persona", p[0]);   // older page code reads this name
            o.put("text", p[1]);
        }
        call.resolve(o);
    }
}
