package app.sublink.tablet;

import android.Manifest;
import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.Base64;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/**
 * The SubLink screen from the PC, in an app.
 *
 * First time: the app searches this Wi-Fi for SubLink and asks to connect; someone taps Allow on
 * the PC (the same 4-digit code shows on both screens) and the app gets the access key. Pasting or
 * tapping the phone link still works as a fallback.
 * After that it finds the PC by itself every time: the PC's name, then its last address, then every
 * address on this Wi-Fi. So a PC restart that changes its address needs nothing from anyone.
 */
public class MainActivity extends Activity {
    static final int PORT = 8765;
    static final int PURPLE = Color.parseColor("#6f2dbd");

    SharedPreferences prefs;
    WebView web;
    LinearLayout panel;          // setup / searching screen, shown instead of the web page
    TextView title, code, message;
    EditText linkBox;
    Button primary, secondary, paste;
    Runnable primaryAction;

    final Handler ui = new Handler(Looper.getMainLooper());
    final ExecutorService scan = Executors.newFixedThreadPool(48);
    final ExecutorService watchdog = Executors.newSingleThreadExecutor();
    String host;                 // the address the page is open on now
    String pairId;               // the "may I connect?" request waiting for Allow on the PC
    boolean searching;
    int misses;
    BtPrinter bt;                // this tablet's Bluetooth label printer (if the PC sends labels here)
    Runnable afterPermission;    // what to do once Bluetooth permission is granted

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON); // stays on during a live
        prefs = getSharedPreferences("sublink", MODE_PRIVATE);
        bt = new BtPrinter(this);
        bt.choose(prefs.getString("printer", null), prefs.getString("printerName", null));
        buildViews();
        new Thread(this::printLoop, "labels").start();
        if (!takeLink(getIntent())) start();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        takeLink(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        ui.removeCallbacks(watch);
        ui.post(watch); // e.g. the tablet woke up after the PC restarted: check right away
    }

    @Override
    protected void onPause() {
        super.onPause();
        ui.removeCallbacks(watch);
    }

    @Override
    public void onBackPressed() {
        if (web.getVisibility() == View.VISIBLE && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    String token() { return prefs.getString("token", null); }

    /** Connected before: find the PC. First time: find SubLink and ask to connect. */
    void start() {
        if (token() == null) pair();
        else find();
    }

    final Runnable retry = this::start;

    // ---- first time: find SubLink and ask the PC to Allow this tablet ------------------------------

    void pair() {
        if (searching) return;
        searching = true;
        pairId = null;
        ui.removeCallbacks(retry);
        showStatus("Looking for SubLink…", null, "Finding the PC on this Wi-Fi.", null);
        final List<String> hosts = wifiNeighbours();
        new Thread(() -> {
            String found = first(hosts, h -> {
                String r = http("GET", h, "/api/hello", null, null);
                return r != null && new JSONObject(r).optBoolean("sublink");
            });
            JSONObject req = null;
            if (found != null) {
                try {
                    String device = (Build.MANUFACTURER + " " + Build.MODEL).trim();
                    String r = http("POST", found, "/api/pair", null,
                            new JSONObject().put("device", device).toString());
                    req = r == null ? null : new JSONObject(r);
                } catch (Exception ignored) {
                    // treated as not found
                }
            }
            final String h = found;
            final JSONObject request = req;
            ui.post(() -> {
                searching = false;
                if (linkBox.getVisibility() == View.VISIBLE) return; // switched to the link screen meanwhile
                if (h == null || request == null || !request.has("id")) {
                    notFound();
                    return;
                }
                pairId = request.optString("id");
                showStatus("Allow this tablet on the PC", request.optString("code"),
                        "SubLink on the PC now shows “" + Build.MODEL + " wants to connect” with this code. "
                                + "Tap Allow there.", null);
                waitForAllow(h, pairId);
            });
        }).start();
    }

    /** Asks the PC every 2 s whether someone tapped Allow (the request lasts 2 minutes). */
    void waitForAllow(final String h, final String id) {
        ui.postDelayed(() -> {
            if (!id.equals(pairId)) return; // left this screen meanwhile
            new Thread(() -> {
                String r = http("GET", h, "/api/pair?id=" + Uri.encode(id), null, null);
                ui.post(() -> {
                    if (!id.equals(pairId)) return;
                    String state = "waiting";
                    JSONObject o = null;
                    try {
                        if (r != null) {
                            o = new JSONObject(r);
                            state = o.optString("state");
                        }
                    } catch (Exception ignored) {
                        // PC busy or briefly gone: keep waiting
                    }
                    if ("ok".equals(state) && o != null && o.optString("token").length() >= 16) {
                        pairId = null;
                        String name = o.optString("name", "");
                        prefs.edit().putString("token", o.optString("token"))
                                .putString("name", name.isEmpty() || "null".equals(name) ? h : name)
                                .putString("last", h).apply();
                        connect(h);
                    } else if ("denied".equals(state)) {
                        pairId = null;
                        showStatus("Not allowed", null, "Someone tapped Deny on the PC.", this::pair);
                    } else if ("expired".equals(state)) {
                        pairId = null;
                        showStatus("Nobody answered", null,
                                "The request on the PC timed out after 2 minutes.", this::pair);
                    } else {
                        waitForAllow(h, id);
                    }
                });
            }).start();
        }, 2000);
    }

    // ---- fallback: the phone link (tapped in Messenger etc., or pasted) -------------------------------

    /** A tapped SubLink link: remember it and connect. Returns true if the intent carried one. */
    boolean takeLink(Intent intent) {
        Uri data = intent == null ? null : intent.getData();
        if (data == null) return false;
        if (!saveLink(data.toString())) {
            showSetup("That link has no SubLink key. Copy the Phone link from SubLink on the PC.");
            return true;
        }
        host = null;
        pairId = null;
        find();
        return true;
    }

    boolean saveLink(String text) {
        Uri u = Uri.parse(text.trim());
        String token = u.getQueryParameter("t"), h = u.getHost();
        if (token == null || token.length() < 16 || h == null || h.isEmpty()) return false;
        prefs.edit().putString("token", token).putString("name", h).putString("last", h).apply();
        return true;
    }

    // ---- finding the PC again (has the key) --------------------------------------------------------

    /** Looks for the PC on every candidate address at once and opens the first that knows our key. */
    void find() {
        if (searching) return;
        searching = true;
        ui.removeCallbacks(retry);
        showStatus("Looking for SubLink…", null, "Finding the PC on this Wi-Fi.", null);
        final String token = token();
        final List<String> hosts = new ArrayList<>();
        addOnce(hosts, prefs.getString("name", null)); // e.g. desktop-m2k8dtm.local
        addOnce(hosts, prefs.getString("last", null)); // the address that worked last time
        for (String h : wifiNeighbours()) addOnce(hosts, h);
        new Thread(() -> {
            final String found = first(hosts, h -> http("GET", h, "/api/board", token, null) != null);
            ui.post(() -> {
                searching = false;
                if (found != null) connect(found);
                else notFound();
            });
        }).start();
    }

    void notFound() {
        showStatus("SubLink not found", null,
                "Check that the PC is on, SubLink is running, and this tablet is on the same Wi-Fi. "
                        + "Trying again…", this::start);
        ui.postDelayed(retry, 5000);
    }

    interface Check {
        boolean at(String host) throws Exception;
    }

    /** The first address that passes the check, trying them all at once; null if none does. */
    String first(List<String> hosts, final Check check) {
        List<Callable<String>> tasks = new ArrayList<>();
        for (final String h : hosts) {
            tasks.add(() -> {
                if (check.at(h)) return h;
                throw new IOException("no SubLink at " + h);
            });
        }
        try {
            return tasks.isEmpty() ? null : scan.invokeAny(tasks, 30, TimeUnit.SECONDS);
        } catch (Exception e) {
            return null;
        }
    }

    static void addOnce(List<String> list, String h) {
        if (h != null && !h.isEmpty() && !list.contains(h)) list.add(h);
    }

    /** Every other address on this tablet's Wi-Fi (the usual 254 of a home network). */
    static List<String> wifiNeighbours() {
        List<String> out = new ArrayList<>();
        try {
            for (NetworkInterface ni : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!ni.isUp() || ni.isLoopback()) continue;
                for (InetAddress a : Collections.list(ni.getInetAddresses())) {
                    if (!(a instanceof Inet4Address) || !a.isSiteLocalAddress()) continue;
                    byte[] b = a.getAddress();
                    String base = (b[0] & 255) + "." + (b[1] & 255) + "." + (b[2] & 255) + ".";
                    for (int i = 1; i < 255; i++) {
                        if (i != (b[3] & 255)) out.add(base + i);
                    }
                }
            }
        } catch (Exception ignored) {
            // no network yet: only the saved addresses are tried
        }
        return out;
    }

    /** One request to SubLink; the response body if it answered 200, else null. */
    static String http(String method, String h, String path, String token, String json) {
        return http(method, h, path, token, json, 4000);
    }

    static String http(String method, String h, String path, String token, String json, int readMs) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://" + h + ":" + PORT + path).openConnection();
            c.setConnectTimeout(1500);
            c.setReadTimeout(readMs);
            c.setRequestMethod(method);
            if (token != null) c.setRequestProperty("X-Token", token);
            if (json != null) {
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                try (OutputStream o = c.getOutputStream()) {
                    o.write(json.getBytes("UTF-8"));
                }
            }
            if (c.getResponseCode() != 200) return null;
            ByteArrayOutputStream buf = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] b = new byte[8192];
                for (int n; (n = in.read(b)) > 0 && buf.size() < 1 << 20; ) buf.write(b, 0, n);
            }
            return buf.toString("UTF-8");
        } catch (IOException e) {
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    void connect(String h) {
        host = h;
        misses = 0;
        prefs.edit().putString("last", h).apply();
        panel.setVisibility(View.GONE);
        web.setVisibility(View.VISIBLE);
        web.loadUrl("http://" + h + ":" + PORT + "/?t=" + Uri.encode(token()));
    }

    /** Every 10 s: is the PC still there? Two misses in a row (PC restarted / new address): find it again. */
    final Runnable watch = new Runnable() {
        @Override
        public void run() {
            ui.postDelayed(this, 10000);
            final String h = host, token = token();
            if (h == null || searching || token == null) return;
            watchdog.execute(() -> {
                final boolean ok = http("GET", h, "/api/board", token, null) != null;
                ui.post(() -> {
                    if (!h.equals(host)) return;
                    if (ok) misses = 0;
                    else if (++misses >= 2) find();
                });
            });
        }
    };

    // ---- this tablet's Bluetooth label printer -------------------------------------------------------

    /**
     * While the PC is set to "Phone/tablet Bluetooth printer": ask it for the next label (it answers
     * within 25 s, a label or nothing), print it, report back. A failed print is reported, and the
     * PC sends it again a little later, in order, so a label is never lost.
     */
    void printLoop() {
        while (true) {
            String h = host, token = token();
            if (h == null || token == null || bt.address == null) {
                BtPrinter.sleep(2000);
                continue;
            }
            String r = http("GET", h, "/api/printjob?wait=25", token, null, 35000);
            JSONObject job = null;
            try {
                job = r == null ? null : new JSONObject(r);
            } catch (Exception ignored) {
                // treated as no answer
            }
            if (job == null) { // PC away (restart, Wi-Fi): the watchdog finds it again
                BtPrinter.sleep(3000);
                continue;
            }
            if (!job.optBoolean("use")) { // the PC prints labels on its own printer
                BtPrinter.sleep(10000);
                continue;
            }
            String id = job.optString("id", "");
            if (id.isEmpty()) continue; // no label within 25 s: ask again
            boolean ok;
            try {
                bt.print(Base64.decode(job.optString("data"), Base64.DEFAULT));
                ok = true;
            } catch (Exception e) {
                ok = false;
            }
            try {
                http("POST", h, "/api/printjob/done", token, new JSONObject().put("id", id).put("ok", ok).toString());
            } catch (Exception ignored) {
                // PC away: it times the label out and sends it again
            }
            printerChanged();
            if (!ok) BtPrinter.sleep(3000);
        }
    }

    /** Tells the Setup tab (if open) that the printer's state changed. */
    void printerChanged() {
        ui.post(() -> web.evaluateJavascript("window.subLinkPrinterState&&subLinkPrinterState()", null));
    }

    /** What the SubLink page can ask the app (window.SubLinkApp in the page). */
    class Bridge {
        @JavascriptInterface
        public String printerInfo() {
            return bt.info().toString();
        }

        @JavascriptInterface
        public void findPrinters() {
            ui.post(() -> withBluetooth(() -> bt.find(list ->
                    web.evaluateJavascript("window.subLinkPrinters&&subLinkPrinters(" + list + ")", null))));
        }

        @JavascriptInterface
        public void choosePrinter(String address) {
            ui.post(() -> withBluetooth(() -> {
                String name = null;
                try {
                    name = bt.adapter.getRemoteDevice(address).getName();
                } catch (Exception ignored) {
                    // no name: the address is shown instead
                }
                prefs.edit().putString("printer", address).putString("printerName", name).apply();
                final String label = name;
                new Thread(() -> {
                    bt.choose(address, label);
                    printerChanged();
                }).start();
            }));
        }

        @JavascriptInterface
        public void forgetPrinter() {
            prefs.edit().remove("printer").remove("printerName").apply();
            new Thread(() -> {
                bt.choose(null, null);
                printerChanged();
            }).start();
        }
    }

    /** Runs `then` once Bluetooth may be used (asks for permission the first time). */
    void withBluetooth(Runnable then) {
        List<String> need = new ArrayList<>();
        if (Build.VERSION.SDK_INT >= 31) {
            need.add(Manifest.permission.BLUETOOTH_SCAN);
            need.add(Manifest.permission.BLUETOOTH_CONNECT);
        } else if (Build.VERSION.SDK_INT >= 23) {
            need.add(Manifest.permission.ACCESS_FINE_LOCATION); // Android needs it to search for BLE printers
        }
        List<String> missing = new ArrayList<>();
        for (String p : need) {
            if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) missing.add(p);
        }
        if (missing.isEmpty()) {
            then.run();
            return;
        }
        afterPermission = then;
        requestPermissions(missing.toArray(new String[0]), 7);
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        Runnable then = afterPermission;
        afterPermission = null;
        if (then != null) then.run(); // without the permission, it finds fewer printers / reports why it can't
    }

    // ---- screens -----------------------------------------------------------------------------------

    void buildViews() {
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.WHITE);

        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);           // the page keeps its settings in localStorage
        s.setMediaPlaybackRequiresUserGesture(false);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                Uri u = Uri.parse(url);
                if (host != null && host.equals(u.getHost()) && u.getPort() == PORT) return false;
                openOutside(url); // anything else (links to other sites) opens in the browser
                return true;
            }

            @Override
            @SuppressWarnings("deprecation")
            public void onReceivedError(WebView view, int code, String description, String failingUrl) {
                find(); // the page itself didn't load: the PC moved or is off
            }
        });
        web.setDownloadListener((url, ua, disposition, mime, length) -> openOutside(url)); // CSV export
        web.addJavascriptInterface(new Bridge(), "SubLinkApp"); // the Setup tab's "This tablet's Bluetooth printer"
        web.setVisibility(View.GONE);
        root.addView(web, new FrameLayout.LayoutParams(-1, -1));

        panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setGravity(Gravity.CENTER_HORIZONTAL);
        int pad = dp(32);
        panel.setPadding(pad, dp(64), pad, pad);

        title = new TextView(this);
        title.setTextSize(26);
        title.setTextColor(PURPLE);
        title.setGravity(Gravity.CENTER);
        panel.addView(title);

        code = new TextView(this);
        code.setTextSize(56);
        code.setTextColor(PURPLE);
        code.setLetterSpacing(0.2f);
        code.setGravity(Gravity.CENTER);
        code.setPadding(0, dp(16), 0, 0);
        panel.addView(code);

        message = new TextView(this);
        message.setTextSize(17);
        message.setTextColor(Color.DKGRAY);
        message.setGravity(Gravity.CENTER);
        message.setPadding(0, dp(16), 0, dp(24));
        panel.addView(message, new LinearLayout.LayoutParams(-1, -2));

        linkBox = new EditText(this);
        linkBox.setHint("http://…:8765/?t=…");
        linkBox.setSingleLine(true);
        linkBox.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        panel.addView(linkBox, new LinearLayout.LayoutParams(-1, -2));

        LinearLayout buttons = new LinearLayout(this);
        buttons.setGravity(Gravity.CENTER);
        buttons.setPadding(0, dp(16), 0, 0);
        paste = button("Paste", v -> {
            ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
            ClipData clip = cm == null ? null : cm.getPrimaryClip();
            if (clip != null && clip.getItemCount() > 0) {
                CharSequence t = clip.getItemAt(0).coerceToText(this);
                if (t != null) linkBox.setText(t.toString().trim());
            }
        });
        primary = button("Try again", v -> {
            if (primaryAction != null) primaryAction.run();
        });
        secondary = button("Use a link instead", v -> showSetup(null));
        buttons.addView(paste);
        buttons.addView(primary);
        buttons.addView(secondary);
        panel.addView(buttons);

        root.addView(panel, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);
    }

    Button button(String text, View.OnClickListener click) {
        Button b = new Button(this);
        b.setText(text);
        b.setOnClickListener(click);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-2, -2);
        lp.setMargins(dp(6), 0, dp(6), 0);
        b.setLayoutParams(lp);
        return b;
    }

    /** The link screen (fallback for when the automatic search can't find the PC). */
    void showSetup(String error) {
        ui.removeCallbacks(retry);
        searching = false;
        pairId = null;
        web.setVisibility(View.GONE);
        panel.setVisibility(View.VISIBLE);
        title.setText("Connect with a link");
        code.setVisibility(View.GONE);
        message.setText(error != null ? error
                : "Only needed if the search can't find the PC. On the PC, type %LOCALAPPDATA%\\SubLink in "
                + "File Explorer, open links.txt and send the phone link to this tablet (Messenger, email…). "
                + "Tap the link and choose SubLink, or copy it and paste it here.");
        linkBox.setVisibility(View.VISIBLE);
        paste.setVisibility(View.VISIBLE);
        primary.setText("Connect");
        primaryAction = () -> {
            if (!saveLink(linkBox.getText().toString())) {
                message.setText("That doesn't look like the SubLink Phone link. It looks like http://…:8765/?t=…");
                return;
            }
            host = null;
            find();
        };
        primary.setVisibility(View.VISIBLE);
        secondary.setText("Search automatically");
        secondary.setOnClickListener(v -> start());
        secondary.setVisibility(View.VISIBLE);
    }

    /** A status screen. retryAction: shows "Try again" running it; null = no buttons but the link one. */
    void showStatus(String head, String codeText, String text, Runnable retryAction) {
        web.setVisibility(View.GONE);
        panel.setVisibility(View.VISIBLE);
        title.setText(head);
        code.setText(codeText == null ? "" : codeText);
        code.setVisibility(codeText == null ? View.GONE : View.VISIBLE);
        message.setText(text);
        linkBox.setVisibility(View.GONE);
        paste.setVisibility(View.GONE);
        primary.setText("Try again");
        primaryAction = retryAction;
        primary.setVisibility(retryAction != null ? View.VISIBLE : View.GONE);
        secondary.setText("Use a link instead");
        secondary.setOnClickListener(v -> showSetup(null));
        secondary.setVisibility(View.VISIBLE);
    }

    void openOutside(String url) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
        } catch (Exception ignored) {
            // no browser on the tablet
        }
    }

    int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }
}
