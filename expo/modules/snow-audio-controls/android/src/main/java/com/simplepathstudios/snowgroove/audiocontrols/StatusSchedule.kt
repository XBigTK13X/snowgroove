package com.simplepathstudios.snowgroove.audiocontrols

// Decides when to next ask the server about a remote device while the app isn't on screen
//
// Assumes this phone is usually the one controlling the remote. Nothing is asked while it is paused.
// While it plays, the only expected change is the next song starting.
// RemoteStatusPing eventually catches anything done from somewhere else.

class StatusSchedule(
    private val clock: () -> Long,
) {
    private class Watch(
        // Null accepts any status
        val expectedPlaying: Boolean?,
        val holdUntil: Long,
        val giveUpAt: Long,
    )

    private var watch: Watch? = null
    private var wasLastStatusHeld = false

    val isHolding: Boolean
        @Synchronized get() = clock() < (watch?.holdUntil ?: 0L)

    // A command was sent. The remote takes a moment to obey, so briefly trust the command over the status.
    @Synchronized
    fun expectCommand(isPlaying: Boolean) {
        val now = clock()
        watch =
            Watch(
                isPlaying,
                now + SnowConfig.REMOTE_COMMAND_HOLD_MILLISECONDS,
                now + SnowConfig.REMOTE_WATCH_TIMEOUT_MILLISECONDS,
            )
    }

    // The current song should be over. The remote can look stopped while it loads the next one.
    @Synchronized
    fun expectNextSong() {
        if (watch == null) {
            watch = Watch(true, 0L, clock() + SnowConfig.REMOTE_WATCH_TIMEOUT_MILLISECONDS)
        }
    }

    // Any single answer will do, but the network may need a few tries after the phone wakes up
    @Synchronized
    fun expectAnyStatus() {
        if (watch == null) {
            watch = Watch(null, 0L, clock() + SnowConfig.REMOTE_WATCH_TIMEOUT_MILLISECONDS)
        }
    }

    @Synchronized
    fun reset() {
        watch = null
    }

    @Synchronized
    fun resolvePlaying(reportedPlaying: Boolean): Boolean {
        wasLastStatusHeld = isHolding
        return if (wasLastStatusHeld) watch?.expectedPlaying ?: reportedPlaying else reportedPlaying
    }

    // Null means don't check again until something happens
    @Synchronized
    fun nextDelay(
        hasStatus: Boolean,
        isPlaying: Boolean,
        songRemainingMilliseconds: Long,
    ): Long? {
        watch?.let { current ->
            val isSettled =
                hasStatus &&
                    !wasLastStatusHeld &&
                    !isHolding &&
                    (current.expectedPlaying == null || current.expectedPlaying == isPlaying)
            if (!isSettled && clock() < current.giveUpAt) {
                return SnowConfig.REMOTE_POLLING_DELAY_MILLISECONDS
            }
            watch = null
        }
        // Retrying an unreachable server forever would drain the battery while away from home
        if (!hasStatus || !isPlaying) return null
        return (songRemainingMilliseconds + SnowConfig.REMOTE_SONG_END_MARGIN_MILLISECONDS)
            .coerceAtLeast(SnowConfig.REMOTE_SONG_END_RETRY_MILLISECONDS)
    }
}
