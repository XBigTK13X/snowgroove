package com.simplepathstudios.snowgroove.audiocontrols

import kotlinx.serialization.json.Json

object SnowConfig {
    val DEBUG_ANDROID_AUDIO: String? = null
    const val USER_INPUT_DEBOUNCE_MILLISECONDS = 1000
    const val WAKE_LOCK_TIMEOUT_MILLISECONDS = 4000L
    const val REMOTE_POLLING_DELAY_MILLISECONDS = 1000L

    // See StatusSchedule
    const val REMOTE_COMMAND_HOLD_MILLISECONDS = 5000L
    const val REMOTE_WATCH_TIMEOUT_MILLISECONDS = 20000L
    const val REMOTE_SONG_END_MARGIN_MILLISECONDS = 2000L
    const val REMOTE_SONG_END_RETRY_MILLISECONDS = 5000L

    // At up to 75% late, this still lands inside Android's 10 minute limit for paused media
    const val REMOTE_PING_DELAY_MILLISECONDS = 5 * 60 * 1000L

    // Android gives a sleeping app about 10 seconds of network access per ping
    const val REMOTE_PING_TIMEOUT_MILLISECONDS = 9000L
    const val REMOTE_PING_RETRY_DELAY_MILLISECONDS = 1000L
    val JSON_RULES =
        Json {
            ignoreUnknownKeys = true
            isLenient = true
            encodeDefaults = true
            explicitNulls = false
        }
}
