package com.lumina.mcp.domain;

/**
 * 微行动承诺状态机：
 * CREATED -> SCHEDULED -> IN_PROGRESS -> COMPLETED
 * 任意非终态 -> CANCELLED / EXPIRED
 */
public enum CommitmentStatus {
    CREATED,
    SCHEDULED,
    IN_PROGRESS,
    COMPLETED,
    CANCELLED,
    EXPIRED;

    private static final StateMachine<CommitmentStatus> MACHINE = build();

    private static StateMachine<CommitmentStatus> build() {
        StateMachine<CommitmentStatus> machine = new StateMachine<>(CommitmentStatus.class);
        machine.allow(CREATED, SCHEDULED, IN_PROGRESS, CANCELLED, EXPIRED);
        machine.allow(SCHEDULED, IN_PROGRESS, CANCELLED, EXPIRED);
        machine.allow(IN_PROGRESS, COMPLETED, CANCELLED, EXPIRED);
        return machine;
    }

    public static CommitmentStatus parse(String raw) {
        if (raw == null || raw.isBlank()) {
            throw new BizException("VALIDATION_ERROR", "缺少承诺状态参数");
        }
        try {
            return CommitmentStatus.valueOf(raw.trim().toUpperCase());
        } catch (IllegalArgumentException ex) {
            throw new BizException("INVALID_STATUS", "未知的承诺状态：" + raw);
        }
    }

    public void assertTransitionTo(CommitmentStatus target) {
        MACHINE.assertTransition(this, target);
    }

    public boolean isTerminal() {
        return MACHINE.isTerminal(this);
    }
}
