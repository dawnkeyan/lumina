package com.lumina.mcp.domain;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;

class StateMachineTest {

    @Test
    void commitmentHappyPath() {
        CommitmentStatus.CREATED.assertTransitionTo(CommitmentStatus.SCHEDULED);
        CommitmentStatus.SCHEDULED.assertTransitionTo(CommitmentStatus.IN_PROGRESS);
        CommitmentStatus.IN_PROGRESS.assertTransitionTo(CommitmentStatus.COMPLETED);
        assertTrue(CommitmentStatus.COMPLETED.isTerminal());
        assertTrue(CommitmentStatus.CANCELLED.isTerminal());
        assertTrue(CommitmentStatus.EXPIRED.isTerminal());
    }

    @Test
    void commitmentRejectsInvalidTransitions() {
        assertFalse(CommitmentStatus.CREATED.isTerminal());
        assertFalse(CommitmentStatus.SCHEDULED.isTerminal());
        BizException ex = assertThrows(
                BizException.class,
                () -> CommitmentStatus.COMPLETED.assertTransitionTo(CommitmentStatus.IN_PROGRESS));
        assertEquals("INVALID_TRANSITION", ex.getCode());
        assertThrows(
                BizException.class,
                () -> CommitmentStatus.CREATED.assertTransitionTo(CommitmentStatus.COMPLETED));
        assertThrows(
                BizException.class,
                () -> CommitmentStatus.parse("UNKNOWN"));
    }

    @Test
    void bookingTransitions() {
        BookingStatus.PENDING.assertTransitionTo(BookingStatus.CONFIRMED);
        BookingStatus.CONFIRMED.assertTransitionTo(BookingStatus.COMPLETED);
        BookingStatus.CONFIRMED.assertTransitionTo(BookingStatus.NO_SHOW);
        BookingStatus.PENDING.assertTransitionTo(BookingStatus.EXPIRED);
        assertTrue(BookingStatus.NO_SHOW.isTerminal());
        assertThrows(
                BizException.class,
                () -> BookingStatus.PENDING.assertTransitionTo(BookingStatus.COMPLETED));
        assertThrows(
                BizException.class,
                () -> BookingStatus.NO_SHOW.assertTransitionTo(BookingStatus.CONFIRMED));
    }
}
