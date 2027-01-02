package com.simplepathstudios.snowgroove.audiocontrols

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.SystemClock
import android.util.Log

// Wakes the phone every few minutes to ask the server if the remote device is really playing
//
// The normal polling loop rarely checks in the background and stalls while the phone sleeps, so
// playback started from somewhere else can go unnoticed. Android takes the service out of the foreground after about 10 minutes of looking
// paused, which can break the volume keys while the screen is off.

class RemoteStatusPing : BroadcastReceiver() {
    override fun onReceive(
        context: Context,
        intent: Intent?,
    ) {
        // Without a running service there is no remote to check, so let the pings end
        val service = SnowgrooveService.runningInstance ?: return
        // Android keeps the phone awake until finish is called
        val pendingResult = goAsync()
        service.pingRemoteStatus { pendingResult.finish() }
    }

    companion object {
        fun schedule(context: Context) {
            try {
                // Inexact, which needs no extra permission. Android may run it up to 75% late.
                alarmManager(context).setAndAllowWhileIdle(
                    AlarmManager.ELAPSED_REALTIME_WAKEUP,
                    SystemClock.elapsedRealtime() + SnowConfig.REMOTE_PING_DELAY_MILLISECONDS,
                    pingIntent(context),
                )
            } catch (exception: Exception) {
                Log.w("Snowgroove", "Unable to schedule the remote status ping", exception)
            }
        }

        fun cancel(context: Context) {
            alarmManager(context).cancel(pingIntent(context))
        }

        private fun alarmManager(context: Context) = context.getSystemService(Context.ALARM_SERVICE) as AlarmManager

        private fun pingIntent(context: Context) =
            PendingIntent.getBroadcast(
                context,
                0,
                Intent(context, RemoteStatusPing::class.java),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
    }
}
