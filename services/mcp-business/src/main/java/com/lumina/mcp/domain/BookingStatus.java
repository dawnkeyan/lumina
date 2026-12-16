package com.lumina.mcp.domain;

/**
 * 咨询/倾诉预约状态机：
 * PENDING -> CONFIRMED -> COMPLETED
 * PENDING -> CANCELLED / EXPIRED
 * CONFIRMED -> CANCELLED / NO_SHOW
 */
public enum BookingStatus {
    PENDING,
    CONFIRMED,
    COMPLETED,
    CANCELLED,
    NO_SHOW,
    EXPIRED;

    private static final StateMachine<BookingStatus> MACHINE = build();

    private static StateMachine<BookingStatus> build() {
        StateMachine<BookingStatus> machine = new StateMachine<>(BookingStatus.class);
        machine.allow(PENDING, CONFIRMED, CANCELLED, EXPIRED);
        machine.allow(CONFIRMED, COMPLETED, CANCELLED, NO_SHOW);
        return machine;
    }

    public static BookingStatus parse(String raw) {
        if (raw == null || raw.isBlank()) {
            throw new BizException("VALIDATION_ERROR", "缺少预约状态参数");
        }
        try {
            return BookingStatus.valueOf(raw.trim().toUpperCase());
        } catch (IllegalArgumentException ex) {
            throw new BizException("INVALID_STATUS", "未知的预约状态：" + raw);
        }
    }

    public void assertTransitionTo(BookingStatus target) {
        MACHINE.assertTransition(this, target);
    }

    public boolean isTerminal() {
        return MACHINE.isTerminal(this);
    }
}
