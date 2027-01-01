package com.simplepathstudios.snowgroove.audiocontrols

import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.support.v4.media.session.MediaSessionCompat
import android.support.v4.media.session.PlaybackStateCompat
import android.view.KeyEvent
import androidx.media.VolumeProviderCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

// This only cares about managing volume keypresses to remote devices
// Typical Android system volume management works fine for local playback
//
// While attached, Android hands volume keys to this class instead of changing the phone's volume.
// Only the direction of each press is used. The phone can't know the remote device's real volume,
// so the server applies the steps to whatever the device is currently set to.
//
// Android only routes keys to a media session that reports an active playback state, and shows a
// pause button for every one of those states. One session can't show play and also get the keys.
// So there are two, and only one of them is in an active playback state at a time.
//   mediaSession  - Linked to the notification, reports the real state, gets the keys while playing
//   volumeSession - Not linked to any notification, gets the keys while the remote isn't playing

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
    private var isHoldingKeys = false

    private val volumeSession =
        MediaSessionCompat(context, "SnowgrooveVolumeSession").apply {
            // Android drops volume keys for a session without a callback
            setCallback(
                object : MediaSessionCompat.Callback() {
                    // Android may choose this session for headset buttons, they belong to the main one
                    override fun onMediaButtonEvent(mediaButtonEvent: Intent): Boolean {
                        @Suppress("DEPRECATION")
                        val keyEvent = mediaButtonEvent.getParcelableExtra<KeyEvent>(Intent.EXTRA_KEY_EVENT)
                        if (keyEvent != null) {
                            this@VolumeManager.mediaSession.controller.dispatchMediaButtonEvent(keyEvent)
                        }
                        return true
                    }
                },
                Handler(Looper.getMainLooper()),
            )
            setPlaybackToRemote(createVolumeProvider())
        }

    val isAttached: Boolean
        get() = musicSessionId != null

    // Attaching happens on a background thread when the progress loop reloads the session
    @Synchronized
    fun attach(sessionId: Int) {
        val wasAttached = isAttached
        musicSessionId = sessionId
        if (!wasAttached) {
            mediaSession.setPlaybackToRemote(createVolumeProvider())
        }
        updateVolumeSession()
    }

    @Synchronized
    fun detach() {
        if (!isAttached) return
        musicSessionId = null
        updateVolumeSession()
        mediaSession.setPlaybackToLocal(AudioManager.STREAM_MUSIC)
    }

    @Synchronized
    fun setPlaying(playing: Boolean) {
        isPlaying = playing
        updateVolumeSession()
    }

    // Only touch the session on a change. Each activation moves it ahead of other apps for volume keys.
    private fun updateVolumeSession() {
        val shouldHoldKeys = isAttached && !isPlaying
        if (shouldHoldKeys == isHoldingKeys) return
        isHoldingKeys = shouldHoldKeys
        if (shouldHoldKeys) {
            volumeSession.isActive = true
            volumeSession.setPlaybackState(
                PlaybackStateCompat
                    .Builder()
                    .setState(PlaybackStateCompat.STATE_PLAYING, 0L, 0.0f)
                    .build(),
            )
        } else {
            // Without a state, Android won't prefer this session for headset buttons either
            volumeSession.setPlaybackState(null)
            volumeSession.isActive = false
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
        volumeSession.release()
        scope.cancel()
        if (wakeLock.isHeld) {
            wakeLock.release()
        }
    }
}
