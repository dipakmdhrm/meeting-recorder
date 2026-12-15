package com.github.meetingrecorder

import com.github.meetingrecorder.audio.RecordingPhase
import com.github.meetingrecorder.ui.main.StatusReaction
import com.github.meetingrecorder.ui.main.reactToServiceStatus
import org.junit.Assert.assertEquals
import org.junit.Test

class ServiceStatusDecisionTest {

    private fun react(phase: RecordingPhase, showingRecording: Boolean = false, ready: Boolean = false) =
        reactToServiceStatus(phase, showingRecording, ready)

    @Test
    fun `recreated ViewModel adopts a recording in progress`() {
        assertEquals(StatusReaction.ADOPT_RECORDING, react(RecordingPhase.RECORDING, ready = true))
    }

    @Test
    fun `recording is never adopted over a result or an error`() {
        assertEquals(StatusReaction.NONE, react(RecordingPhase.RECORDING, ready = false))
    }

    @Test
    fun `recording it already shows needs nothing`() {
        assertEquals(StatusReaction.NONE, react(RecordingPhase.RECORDING, showingRecording = true))
    }

    @Test
    fun `stop from the button or the notification is handled`() {
        assertEquals(StatusReaction.HANDLE_STOP, react(RecordingPhase.STOPPED, showingRecording = true))
    }

    @Test
    fun `failed start is handled like a stop`() {
        assertEquals(StatusReaction.HANDLE_STOP, react(RecordingPhase.FAILED, showingRecording = true))
    }

    @Test
    fun `stale status from an earlier recording is ignored`() {
        assertEquals(StatusReaction.NONE, react(RecordingPhase.STOPPED, ready = true))
        assertEquals(StatusReaction.NONE, react(RecordingPhase.FAILED, ready = true))
        assertEquals(StatusReaction.NONE, react(RecordingPhase.IDLE, ready = true))
    }

    @Test
    fun `starting up before the service reports is not a stop`() {
        assertEquals(StatusReaction.NONE, react(RecordingPhase.IDLE, showingRecording = true))
    }
}
