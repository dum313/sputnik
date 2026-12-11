package app.sputnik.companion;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import java.util.concurrent.CopyOnWriteArraySet;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;

/** A foreground attempt gives immediate feedback; persisted Android jobs survive process death and reboot. */
public final class SyncService extends JobService {
    private static final int RETRY = 41820, PERIODIC = 41821;
    private static final ExecutorService WORKER = Executors.newSingleThreadExecutor();
    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final AtomicBoolean wanted = new AtomicBoolean(), running = new AtomicBoolean();
    private static final CopyOnWriteArraySet<Runnable> observers = new CopyOnWriteArraySet<>();
    private final java.util.Set<JobParameters> activeJobs = new java.util.HashSet<>();

    static boolean stillPaired(Context c, MacClient expected) throws Exception {
        MacClient current = new DeviceStore(c).load();
        return current != null && expected.pin.equals(current.pin) && expected.token.equals(current.token);
    }

    static void observe(Runnable listener, boolean add) {
        if (add) observers.add(listener);
        else observers.remove(listener);
    }

    static void changed() {
        MAIN.post(() -> { for (Runnable r : observers) r.run(); });
    }

    private static void arm(Context c, boolean retry) {
        if (!new DeviceStore(c).hasPairing()) return;
        JobScheduler scheduler = c.getSystemService(JobScheduler.class);
        ComponentName component = new ComponentName(c, SyncService.class);
        try {
            if (scheduler.getPendingJob(PERIODIC) == null) {
                scheduler.schedule(new JobInfo.Builder(PERIODIC, component)
                        .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
                        .setPeriodic(15 * 60 * 1000L).build());
            }
            if (retry && scheduler.getPendingJob(RETRY) == null) {
                scheduler.schedule(new JobInfo.Builder(RETRY, component)
                        .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPersisted(true)
                        .setMinimumLatency(5000).setBackoffCriteria(30000, JobInfo.BACKOFF_POLICY_EXPONENTIAL)
                        .build());
            }
        } catch (RuntimeException unavailable) {
            // The record is already durable. Opening the app also resumes delivery.
        }
    }

    static void cancel(Context c) {
        JobScheduler jobs = c.getSystemService(JobScheduler.class);
        jobs.cancel(RETRY);
        jobs.cancel(PERIODIC);
        changed();
    }

    static void request(Context context) {
        Context app = context.getApplicationContext();
        if (!new DeviceStore(app).hasPairing()) return;
        arm(app, true);
        wanted.set(true);
        if (running.compareAndSet(false, true)) {
            WORKER.execute(() -> {
                try {
                    while (wanted.getAndSet(false))
                        synchronize(app);
                } finally {
                    running.set(false);
                    if (wanted.get()) request(app);
                }
            });
        }
    }

    private static boolean synchronize(Context context) {
        MacClient mac = null;
        try {
            DeviceStore store = new DeviceStore(context);
            mac = store.load();
            if (mac == null) return true;
            boolean finished = CaptureQueue.get(context).deliver(context, mac);
            if (!stillPaired(context, mac)) return true;
            NextWidget.sync(context, mac);
            Reminders.sync(context, mac);
            if (stillPaired(context, mac))
                finished = VoiceQueue.deliver(context, mac) && finished;
            if (!finished) arm(context, true);
            return finished;
        } catch (MacClient.ApiError http) {
            if (mac != null && (http.status == 401 || http.status == 403)) {
                try {
                    new DeviceStore(context).clearIfCurrent(mac);
                    return true;
                } catch (Exception unavailable) {
                    return false;
                }
            }
            return false;
        } catch (Exception unavailable) {
            return false;
        } finally {
            changed();
        }
    }

    @Override public boolean onStartJob(JobParameters params) {
        activeJobs.add(params);
        WORKER.execute(() -> {
            boolean delivered = synchronize(getApplicationContext());
            MAIN.post(() -> {
                if (activeJobs.remove(params))
                    jobFinished(params, !delivered && params.getJobId() == RETRY);
            });
        });
        return true;
    }
    @Override public boolean onStopJob(JobParameters params) {
        activeJobs.remove(params);
        return params.getJobId() == RETRY;
    }
}
