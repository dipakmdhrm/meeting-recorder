package com.github.meetingrecorder.ui.main

import com.github.meetingrecorder.audio.RecordingPhase

/** How [MainViewModel] reacts to an update of [com.github.meetingrecorder.audio.RecordingService.status]. */
enum class StatusReaction {
    /** The service is recording but this ViewModel didn't start it (it was recreated): show it. */
    ADOPT_RECORDING,

    /** The recording this ViewModel shows has ended (Stop button, notification action, failed start). */
    HANDLE_STOP,

    NONE,
}

/**
 * Pure decision, extracted so it is unit-testable without Android: the service owns the recording,
 * and the ViewModel follows it. A recording is adopted only by an idle ViewModel (never over a
 * result or an error), and a stop or failure only matters while the ViewModel shows a recording, so
 * a stale STOPPED status from an earlier recording is ignored.
 */
fun reactToServiceStatus(
    phase: RecordingPhase,
    showingRecording: Boolean,
    ready: Boolean,
): StatusReaction = when {
    phase == RecordingPhase.RECORDING && ready -> StatusReaction.ADOPT_RECORDING
    phase == RecordingPhase.STOPPED && showingRecording -> StatusReaction.HANDLE_STOP
    phase == RecordingPhase.FAILED && showingRecording -> StatusReaction.HANDLE_STOP
    else -> StatusReaction.NONE
}
