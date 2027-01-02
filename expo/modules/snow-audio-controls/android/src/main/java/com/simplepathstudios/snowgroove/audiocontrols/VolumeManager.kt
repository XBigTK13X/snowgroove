package com.simplepathstudios.snowgroove.audiocontrols

import android.content.Context
import android.media.AudioManager
import android.os.PowerManager
import android.support.v4.media.session.MediaSessionCompat
import androidx.media.VolumeProviderCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

// This only cares about managing volume keypresses to remote devices
// Typical Android system volume management works fine for local playback
//
// While a remote device is playing, Android hands volume keys to this class instead of changing the
// phone's volume. Only the direction of each press is used. The phone can't know the remote device's
// real volume, so the server applies the steps to whatever the device is currently set to.
//
// While the remote isn't playing, the media session is marked as local. Android then handles the keys
// as if this app wasn't involved. Android shows a cast column in the volume panel for every session
// marked as remote, so never leave one marked that way while it shouldn't get the keys.

class VolumeManager(
    context: Context,
    private val mediaSession: MediaSessionCompat,
) {
    private val powerManager = context.getSystemService(Context.POWER_SERVICE) as PowerManager
    private val wakeLock: PowerManager.WakeLock =
        powerManager
            .newWakeLock(
                PowerManager.PARTIAL_WAKE_LOCK,
                "snowgroove:volume_wake_lock",
            ).apply { setReferenceCounted(false) }

    // Key presses arrive on the main thread, so the step bookkeeping stays there too
    private val scope = CoroutineScope(Dispatchers.Main + SupervisorJob())
    private var pendingSteps = 0
    private var isSending = false

    @Volatile
    private var musicSessionId: Int? = null
    private var isPlaying = false
    private var isRoutedToRemote = false

    val isAttached: Boolean
        get() = musicSessionId != null

    // Attaching happens on a background thread when the progress loop reloads the session
    @Synchronized
    fun attach(sessionId: Int) {
        musicSessionId = sessionId
        updateRouting()
    }

    @Synchronized
    fun detach() {
        musicSessionId = null
        updateRouting()
    }

    @Synchronized
    fun setPlaying(playing: Boolean) {
        isPlaying = playing
        updateRouting()
    }

    // Statuses arrive constantly, so only touch the session on a change
    private fun updateRouting() {
        val shouldRouteToRemote = isAttached && isPlaying
        if (shouldRouteToRemote == isRoutedToRemote) return
        isRoutedToRemote = shouldRouteToRemote
        if (shouldRouteToRemote) {
            mediaSession.setPlaybackToRemote(createVolumeProvider())
        } else {
            mediaSession.setPlaybackToLocal(AudioManager.STREAM_MUSIC)
        }
    }

    // A provider can only belong to one session
    // The volume reported here is a placeholder, and never reaches the remote device
    private fun createVolumeProvider() =
        object : VolumeProviderCompat(VOLUME_CONTROL_RELATIVE, 100, 50) {
            override fun onAdjustVolume(direction: Int) {
                handleVolumeKey(direction)
            }
        }

    // An exact volume, picked with the slider in the app
    fun setVolume(percent: Double) {
        val sessionId = musicSessionId ?: return
        val boundedPercent = percent.coerceIn(0.0, 1.0)
        ApiClient.setRemoteVolume(sessionId, boundedPercent, wakeLock)
        SnowEvents.send(
            "volumeChanged",
            mapOf("percent" to boundedPercent, "remoteId" to sessionId),
        )
    }

    private fun handleVolumeKey(direction: Int) {
        // Android sends a zero when the key is released
        if (direction == 0 || !isAttached) return

        // Keeps the CPU up long enough to send with the screen off. Expires by itself.
        wakeLock.acquire(SnowConfig.WAKE_LOCK_TIMEOUT_MILLISECONDS)
        scope.launch {
            pendingSteps += direction
            sendPendingSteps()
        }
    }

    // The first press sends immediately. Presses made during a request are combined into the next one.
    private suspend fun sendPendingSteps() {
        if (isSending) return
        isSending = true
        try {
            while (pendingSteps != 0) {
                val steps = pendingSteps
                pendingSteps = 0
                val sessionId = musicSessionId ?: return
                ApiClient.stepRemoteVolume(sessionId, steps)
                SnowEvents.send(
                    "volumeChanged",
                    mapOf("steps" to steps, "remoteId" to sessionId),
                )
            }
        } finally {
            isSending = false
        }
    }

    fun cleanup() {
        detach()
        scope.cancel()
        if (wakeLock.isHeld) {
            wakeLock.release()
        }
    }
}
