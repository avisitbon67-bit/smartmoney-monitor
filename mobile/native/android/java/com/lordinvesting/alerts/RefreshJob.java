package com.lordinvesting.alerts;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.os.Build;

/** Downloads fresh data about every 15 minutes (the shortest Android allows) while a widget is on the home screen. */
public class RefreshJob extends JobService {
    private static final int EVERY = 7101, ONCE = 7102;

    private static boolean add(Context c, JobInfo.Builder b) {
        JobScheduler s = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        return s != null && s.schedule(b.setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build()) == JobScheduler.RESULT_SUCCESS;
    }
    static void schedule(Context c) { add(c, new JobInfo.Builder(EVERY, new ComponentName(c, RefreshJob.class)).setPeriodic(15 * 60000L)); }
    /** At once. From Android 12 as an expedited job, which battery saver does not hold back or cut from the network. */
    static void now(Context c) {
        if (!WidgetRender.any(c)) return;
        ComponentName me = new ComponentName(c, RefreshJob.class);
        if (Build.VERSION.SDK_INT >= 31 && add(c, new JobInfo.Builder(ONCE, me).setExpedited(true))) return;
        add(c, new JobInfo.Builder(ONCE, me).setMinimumLatency(0));      // older phones, or today's share of expedited work is used up
    }
    static void stop(Context c) { JobScheduler s = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE); if (s != null) { s.cancel(EVERY); s.cancel(ONCE); } }

    @Override public boolean onStartJob(JobParameters p) {
        new Thread(() -> { boolean ok = WidgetData.fetch(getApplicationContext()); WidgetRender.updateAll(getApplicationContext()); jobFinished(p, !ok && p.getJobId() == ONCE); }).start();
        return true;
    }
    @Override public boolean onStopJob(JobParameters p) { return false; }
}
