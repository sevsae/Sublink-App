package app.sublink.tablet;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.io.IOException;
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
 * The SubLink screen from the PC, in an app. The phone link is given once (tap it, or paste it);
 * after that the app finds the PC by itself every time: the PC's name, then its last address,
 * then every address on this Wi-Fi. So a PC restart that changes its address needs no new link.
 */
public class MainActivity extends Activity {
    static final int PORT = 8765;
    static final int PURPLE = Color.parseColor("#6f2dbd");

    SharedPreferences prefs;
    WebView web;
    LinearLayout panel;          // setup / searching screen, shown instead of the web page
    TextView title, message;
    EditText linkBox;
    Button primary, secondary, paste;

    final Handler ui = new Handler(Looper.getMainLooper());
    final ExecutorService scan = Executors.newFixedThreadPool(48);
    final ExecutorService watchdog = Executors.newSingleThreadExecutor();
    String host;                 // the address the page is open on now
    boolean searching;
    int misses;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON); // stays on during a live
        prefs = getSharedPreferences("sublink", MODE_PRIVATE);
        buildViews();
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

    // ---- the link (address + access key) ---------------------------------------------------------

    /** A tapped SubLink link: remember it and connect. Returns true if the intent carried one. */
    boolean takeLink(Intent intent) {
        Uri data = intent == null ? null : intent.getData();
        if (data == null) return false;
        if (!saveLink(data.toString())) {
            showSetup("That link has no SubLink key. Copy the Phone link from SubLink on the PC.");
            return true;
        }
        host = null;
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

    String token() { return prefs.getString("token", null); }

    void start() {
        if (token() == null) showSetup(null);
        else find();
    }

    // ---- finding the PC ----------------------------------------------------------------------------

    /** Looks for the PC on every candidate address at once and opens the first that answers. */
    void find() {
        if (searching) return;
        searching = true;
        ui.removeCallbacks(retry);
        showStatus("Looking for SubLink…", "Finding the PC on this Wi-Fi.", false);
        final String token = token();
        final List<String> hosts = new ArrayList<>();
        addOnce(hosts, prefs.getString("name", null)); // e.g. desktop-m2k8dtm.local
        addOnce(hosts, prefs.getString("last", null)); // the address that worked last time
        for (String h : wifiNeighbours()) addOnce(hosts, h);
        new Thread(() -> {
            String found = null;
            List<Callable<String>> tasks = new ArrayList<>();
            for (final String h : hosts) {
                tasks.add(() -> {
                    if (probe(h, token)) return h;
                    throw new IOException("no SubLink at " + h);
                });
            }
            try {
                found = scan.invokeAny(tasks, 30, TimeUnit.SECONDS); // first PC that knows our key
            } catch (Exception ignored) {
                // nobody answered
            }
            final String result = found;
            ui.post(() -> {
                searching = false;
                if (result != null) {
                    connect(result);
                } else {
                    showStatus("SubLink not found",
                            "Check that the PC is on, SubLink is running, and this tablet is on the same Wi-Fi. "
                                    + "Trying again…", true);
                    ui.postDelayed(retry, 5000);
                }
            });
        }).start();
    }

    final Runnable retry = this::find;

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

    /** True if SubLink with our access key answers at this address. */
    static boolean probe(String h, String token) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://" + h + ":" + PORT + "/api/board").openConnection();
            c.setConnectTimeout(1500);
            c.setReadTimeout(4000);
            c.setRequestProperty("X-Token", token);
            return c.getResponseCode() == 200;
        } catch (IOException e) {
            return false;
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
                final boolean ok = probe(h, token);
                ui.post(() -> {
                    if (!h.equals(host)) return;
                    if (ok) misses = 0;
                    else if (++misses >= 2) find();
                });
            });
        }
    };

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
        primary = button("Connect", v -> onPrimary());
        secondary = button("Change link", v -> showSetup(null));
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

    void onPrimary() {
        if (linkBox.getVisibility() != View.VISIBLE) { // "Try again" on the searching screen
            find();
            return;
        }
        if (!saveLink(linkBox.getText().toString())) {
            message.setText("That doesn't look like the SubLink Phone link. It looks like http://…:8765/?t=…");
            return;
        }
        host = null;
        find();
    }

    void showSetup(String error) {
        ui.removeCallbacks(retry);
        searching = false;
        web.setVisibility(View.GONE);
        panel.setVisibility(View.VISIBLE);
        title.setText("Connect to SubLink");
        message.setText(error != null ? error
                : "On the PC, open SubLink → Setup → Connect a phone and send the Phone link to this tablet "
                + "(Messenger, email…). Tap the link and choose SubLink, or copy it and paste it here. "
                + "You only do this once.");
        linkBox.setVisibility(View.VISIBLE);
        paste.setVisibility(View.VISIBLE);
        primary.setText("Connect");
        primary.setVisibility(View.VISIBLE);
        secondary.setVisibility(View.GONE);
    }

    void showStatus(String head, String text, boolean canRetry) {
        web.setVisibility(View.GONE);
        panel.setVisibility(View.VISIBLE);
        title.setText(head);
        message.setText(text);
        linkBox.setVisibility(View.GONE);
        paste.setVisibility(View.GONE);
        primary.setText("Try again");
        primary.setVisibility(canRetry ? View.VISIBLE : View.GONE);
        secondary.setVisibility(canRetry ? View.VISIBLE : View.GONE);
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
