package com.lordinvesting.alerts;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;

/** Downloads fresh data about every 15 minutes (the shortest Android allows) while a widget is on the home screen. */
public class RefreshJob extends JobService {
    private static final int EVERY = 7101, ONCE = 7102;

    private static void add(Context c, JobInfo.Builder b) {
        JobScheduler s = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        if (s != null) s.schedule(b.setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build());
    }
    static void schedule(Context c) { add(c, new JobInfo.Builder(EVERY, new ComponentName(c, RefreshJob.class)).setPeriodic(15 * 60000L)); }
    static void now(Context c) { if (WidgetRender.any(c)) add(c, new JobInfo.Builder(ONCE, new ComponentName(c, RefreshJob.class)).setMinimumLatency(0)); }
    static void stop(Context c) { JobScheduler s = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE); if (s != null) { s.cancel(EVERY); s.cancel(ONCE); } }

    @Override public boolean onStartJob(JobParameters p) {
        new Thread(() -> { boolean ok = WidgetData.fetch(getApplicationContext()); WidgetRender.updateAll(getApplicationContext()); jobFinished(p, !ok && p.getJobId() == ONCE); }).start();
        return true;
    }
    @Override public boolean onStopJob(JobParameters p) { return false; }
}
