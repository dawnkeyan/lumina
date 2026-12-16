package com.lumina.mcp.domain;

import java.util.Arrays;
import java.util.EnumMap;
import java.util.EnumSet;
import java.util.Map;
import java.util.Set;

/**
 * 通用有限状态机：显式声明合法流转，非法流转抛 BizException。
 */
public final class StateMachine<S extends Enum<S>> {

    private final Map<S, Set<S>> allowed;

    public StateMachine(Class<S> type) {
        this.allowed = new EnumMap<>(type);
        for (S value : type.getEnumConstants()) {
            allowed.put(value, EnumSet.noneOf(type));
        }
    }

    public StateMachine<S> allow(S from, S... targets) {
        allowed.get(from).addAll(Arrays.asList(targets));
        return this;
    }

    public boolean canTransition(S from, S to) {
        return allowed.getOrDefault(from, Set.of()).contains(to);
    }

    public void assertTransition(S from, S to) {
        if (!canTransition(from, to)) {
            throw new BizException(
                    "INVALID_TRANSITION",
                    "非法状态流转：" + from + " -> " + to + "（当前状态允许流转到 " + allowed.get(from) + "）");
        }
    }

    public boolean isTerminal(S status) {
        return allowed.getOrDefault(status, Set.of()).isEmpty();
    }
}
