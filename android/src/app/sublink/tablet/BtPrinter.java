package app.sublink.tablet;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothGatt;
import android.bluetooth.BluetoothGattCallback;
import android.bluetooth.BluetoothGattCharacteristic;
import android.bluetooth.BluetoothGattService;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.bluetooth.BluetoothSocket;
import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanResult;
import android.content.Context;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.IOException;
import java.io.OutputStream;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * The tablet's Bluetooth label printer. The PC makes each label (TSPL bytes, the same as for a USB
 * printer); this sends them as they are. Works with classic Bluetooth printers (serial port, SPP)
 * and Bluetooth Low Energy ones (a writable characteristic), whichever the printer speaks.
 */
@SuppressWarnings({"deprecation", "MissingPermission"})
class BtPrinter {
    static final UUID SPP = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB");
    /** Write characteristics used by common BLE label/receipt printers, tried first. */
    static final String[] KNOWN_WRITE = {"0000ff02", "49535343-8841", "0000fff2", "00002af1", "0000ae01", "0000ffe1"};

    interface Found {
        void on(JSONArray printers);
    }

    final Context ctx;
    final BluetoothAdapter adapter;
    final Handler main = new Handler(Looper.getMainLooper());
    volatile String address, name, state = "no printer chosen";

    // classic
    BluetoothSocket socket;
    OutputStream out;
    // BLE
    BluetoothGatt gatt;
    BluetoothGattCharacteristic ch;
    volatile int chunk = 20;
    volatile CountDownLatch ready, wrote;

    BtPrinter(Context c) {
        ctx = c.getApplicationContext();
        BluetoothManager m = (BluetoothManager) ctx.getSystemService(Context.BLUETOOTH_SERVICE);
        adapter = m == null ? null : m.getAdapter();
    }

    synchronized void choose(String addr, String label) {
        close();
        address = addr == null || addr.isEmpty() ? null : addr;
        name = label;
        state = address == null ? "no printer chosen" : "ready: " + shown();
    }

    String shown() {
        return name != null && !name.isEmpty() ? name : address;
    }

    JSONObject info() {
        try {
            return new JSONObject().put("address", address == null ? "" : address)
                    .put("name", name == null ? "" : name).put("state", state);
        } catch (Exception e) {
            return new JSONObject();
        }
    }

    /** Prints one label. One fresh reconnect if the first try fails; then the PC retries it later. */
    synchronized void print(byte[] data) throws IOException {
        if (address == null) throw new IOException("no printer chosen");
        if (adapter == null) throw new IOException("this tablet has no Bluetooth");
        if (!adapter.isEnabled()) {
            state = "Bluetooth is off: turn it on";
            throw new IOException(state);
        }
        try {
            connect();
            write(data);
        } catch (IOException | RuntimeException first) {
            close();
            try {
                connect();
                write(data);
            } catch (IOException | RuntimeException e) {
                close();
                state = "can't reach " + shown() + ": is it on?";
                throw new IOException(state, e);
            }
        }
        state = "printing on " + shown();
    }

    void connect() throws IOException {
        if (out != null || ch != null) return;
        BluetoothDevice d = adapter.getRemoteDevice(address);
        try {
            adapter.cancelDiscovery(); // discovery slows a connection down a lot
        } catch (SecurityException ignored) {
            // no scan permission: fine
        }
        if (d.getType() != BluetoothDevice.DEVICE_TYPE_LE) {
            try {
                socket = d.createRfcommSocketToServiceRecord(SPP);
                socket.connect();
                out = socket.getOutputStream();
                return;
            } catch (IOException first) {
                close();
                try {
                    socket = d.createInsecureRfcommSocketToServiceRecord(SPP);
                    socket.connect();
                    out = socket.getOutputStream();
                    return;
                } catch (IOException e) {
                    close();
                    if (d.getType() == BluetoothDevice.DEVICE_TYPE_CLASSIC) throw e;
                    // dual-mode / unknown: try Low Energy below
                }
            }
        }
        connectLe(d);
    }

    void connectLe(BluetoothDevice d) throws IOException {
        ready = new CountDownLatch(1);
        BluetoothGattCallback cb = new BluetoothGattCallback() {
            @Override
            public void onConnectionStateChange(BluetoothGatt g, int status, int newState) {
                if (newState == BluetoothProfile.STATE_CONNECTED) {
                    if (!g.requestMtu(185)) g.discoverServices();
                } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                    ch = null;
                    ready.countDown();
                    CountDownLatch w = wrote;
                    if (w != null) w.countDown();
                }
            }

            @Override
            public void onMtuChanged(BluetoothGatt g, int mtu, int status) {
                if (status == BluetoothGatt.GATT_SUCCESS) chunk = Math.max(20, mtu - 3);
                g.discoverServices();
            }

            @Override
            public void onServicesDiscovered(BluetoothGatt g, int status) {
                ch = pickWritable(g);
                ready.countDown();
            }

            @Override
            public void onCharacteristicWrite(BluetoothGatt g, BluetoothGattCharacteristic c, int status) {
                CountDownLatch w = wrote;
                if (w != null) w.countDown();
            }
        };
        gatt = Build.VERSION.SDK_INT >= 23
                ? d.connectGatt(ctx, false, cb, BluetoothDevice.TRANSPORT_LE)
                : d.connectGatt(ctx, false, cb);
        try {
            if (!ready.await(15, TimeUnit.SECONDS)) throw new IOException("printer didn't answer");
        } catch (InterruptedException e) {
            throw new IOException(e);
        }
        if (ch == null) {
            close();
            throw new IOException("no way to send labels to this printer");
        }
    }

    static BluetoothGattCharacteristic pickWritable(BluetoothGatt g) {
        BluetoothGattCharacteristic any = null;
        for (BluetoothGattService s : g.getServices()) {
            String su = s.getUuid().toString();
            if (su.startsWith("00001800") || su.startsWith("00001801") || su.startsWith("0000180a")) continue;
            for (BluetoothGattCharacteristic c : s.getCharacteristics()) {
                int p = c.getProperties();
                if ((p & (BluetoothGattCharacteristic.PROPERTY_WRITE
                        | BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE)) == 0) continue;
                String cu = c.getUuid().toString();
                for (String k : KNOWN_WRITE) if (cu.startsWith(k)) return c;
                if (any == null) any = c;
            }
        }
        return any;
    }

    void write(byte[] data) throws IOException {
        if (out != null) {
            out.write(data);
            out.flush();
            return;
        }
        BluetoothGattCharacteristic c = ch;
        BluetoothGatt g = gatt;
        if (c == null || g == null) throw new IOException("printer disconnected");
        boolean noResponse = (c.getProperties() & BluetoothGattCharacteristic.PROPERTY_WRITE_NO_RESPONSE) != 0;
        c.setWriteType(noResponse ? BluetoothGattCharacteristic.WRITE_TYPE_NO_RESPONSE
                : BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT);
        int n = chunk;
        for (int i = 0; i < data.length; i += n) {
            byte[] part = new byte[Math.min(n, data.length - i)];
            System.arraycopy(data, i, part, 0, part.length);
            wrote = new CountDownLatch(1);
            c.setValue(part);
            boolean sent = false;
            for (int t = 0; t < 50 && !(sent = g.writeCharacteristic(c)); t++) sleep(20); // radio busy
            if (!sent) throw new IOException("printer stopped taking data");
            try {
                if (!wrote.await(3, TimeUnit.SECONDS)) throw new IOException("printer stopped answering");
            } catch (InterruptedException e) {
                throw new IOException(e);
            }
            if (ch == null) throw new IOException("printer disconnected");
        }
    }

    synchronized void close() {
        try {
            if (socket != null) socket.close();
        } catch (IOException ignored) {
            // already closed
        }
        socket = null;
        out = null;
        if (gatt != null) {
            try {
                gatt.disconnect();
                gatt.close();
            } catch (RuntimeException ignored) {
                // already gone
            }
        }
        gatt = null;
        ch = null;
    }

    /** Paired devices at once, plus Low Energy printers nearby from a 6-second search. */
    void find(final Found done) {
        final Map<String, JSONObject> seen = new LinkedHashMap<>();
        if (adapter == null || !adapter.isEnabled()) {
            done.on(new JSONArray());
            return;
        }
        try {
            for (BluetoothDevice d : adapter.getBondedDevices()) add(seen, d, true);
        } catch (SecurityException ignored) {
            // no permission: the search below may still find it
        }
        final BluetoothLeScanner scanner = adapter.getBluetoothLeScanner();
        if (scanner == null) {
            done.on(new JSONArray(seen.values()));
            return;
        }
        final ScanCallback cb = new ScanCallback() {
            @Override
            public void onScanResult(int type, ScanResult r) {
                synchronized (seen) {
                    add(seen, r.getDevice(), false);
                }
            }
        };
        try {
            scanner.startScan(cb);
        } catch (SecurityException e) {
            done.on(new JSONArray(seen.values()));
            return;
        }
        main.postDelayed(() -> {
            try {
                scanner.stopScan(cb);
            } catch (RuntimeException ignored) {
                // Bluetooth turned off meanwhile
            }
            synchronized (seen) {
                done.on(new JSONArray(seen.values()));
            }
        }, 6000);
    }

    static void add(Map<String, JSONObject> seen, BluetoothDevice d, boolean paired) {
        String n;
        try {
            n = d.getName();
        } catch (SecurityException e) {
            n = null;
        }
        if (!paired && (n == null || n.isEmpty())) return; // unnamed nearby gadgets: not a printer you'd pick
        if (seen.containsKey(d.getAddress())) return;
        try {
            seen.put(d.getAddress(), new JSONObject().put("address", d.getAddress())
                    .put("name", n == null ? "" : n).put("paired", paired));
        } catch (Exception ignored) {
            // can't happen with plain strings
        }
    }

    static void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }
}
