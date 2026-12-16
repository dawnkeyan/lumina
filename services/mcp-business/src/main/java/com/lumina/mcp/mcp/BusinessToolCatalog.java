package com.lumina.mcp.mcp;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import com.lumina.mcp.service.BookingService;
import com.lumina.mcp.service.CommitmentService;
import com.lumina.mcp.service.OutboxService;
import com.lumina.mcp.service.ReconciliationService;

/**
 * 业务 MCP 工具目录：承诺（微行动）、预约（咨询）、对账与概览。
 */
@Configuration
public class BusinessToolCatalog {

    private static final List<String> COMMITMENT_STATUSES = List.of("CREATED", "SCHEDULED", "IN_PROGRESS",
            "COMPLETED", "CANCELLED", "EXPIRED");

    private static final List<String> BOOKING_STATUSES = List.of("PENDING", "CONFIRMED", "COMPLETED", "CANCELLED",
            "NO_SHOW", "EXPIRED");

    @Bean
    public McpTool createCommitmentTool(CommitmentService service) {
        Map<String, Object> props = new LinkedHashMap<>();
        props.put("userId", Schemas.string("用户 ID"));
        props.put("title", Schemas.string("承诺标题（不超过 200 字）"));
        props.put("actionText", Schemas.string("5 分钟内可完成的微行动内容"));
        props.put("dueAt", Schemas.string("可选，提醒/截止时间（ISO-8601，例如 2026-12-16T10:00:00Z）"));
        props.put("sessionId", Schemas.string("可选，Harness 会话 ID"));
        props.put("turnId", Schemas.string("可选，Harness Turn ID"));
        props.put("idempotencyKey", Schemas.string("可选，幂等键"));
        return new SimpleMcpTool(
                "create_commitment",
                "为用户创建微行动承诺；带 dueAt 时初始状态为 SCHEDULED，否则为 CREATED",
                Schemas.object(List.of("userId", "title", "actionText"), props),
                service::create);
    }

    @Bean
    public McpTool updateCommitmentStatusTool(CommitmentService service) {
        Map<String, Object> props = new LinkedHashMap<>();
        props.put("commitmentId", Schemas.string("承诺 ID"));
        props.put("targetStatus", Schemas.enumString("目标状态", COMMITMENT_STATUSES));
        props.put("reason", Schemas.string("可选，状态变更原因"));
        props.put("idempotencyKey", Schemas.string("可选，幂等键"));
        return new SimpleMcpTool(
                "update_commitment_status",
                "按状态机更新承诺状态（CREATED -> SCHEDULED -> IN_PROGRESS -> COMPLETED / CANCELLED / EXPIRED）",
                Schemas.object(List.of("commitmentId", "targetStatus"), props),
                service::updateStatus);
    }

    @Bean
    public McpTool getCommitmentTool(CommitmentService service) {
        Map<String, Object> props = new LinkedHashMap<>();
        props.put("commitmentId", Schemas.string("承诺 ID"));
        return new SimpleMcpTool(
                "get_commitment",
                "查询单个承诺",
                Schemas.object(List.of("commitmentId"), props),
                service::get);
    }

    @Bean
    public McpTool listCommitmentsTool(CommitmentService service) {
        Map<String, Object> props = new LinkedHashMap<>();
        props.put("userId", Schemas.string("用户 ID"));
        props.put("status", Schemas.enumString("可选，按状态过滤", COMMITMENT_STATUSES));
        props.put("limit", Schemas.integer("返回条数上限", 1, 100, 20));
        return new SimpleMcpTool(
                "list_commitments",
                "按用户列出承诺（可按状态过滤）",
                Schemas.object(List.of("userId"), props),
                service::list);
    }

    @Bean
    public McpTool createBookingTool(BookingService service) {
        Map<String, Object> props = new LinkedHashMap<>();
        props.put("userId", Schemas.string("用户 ID"));
        props.put("counselorId", Schemas.string("咨询师/倾听者 ID"));
        props.put("slotTime", Schemas.string("预约时间（ISO-8601）"));
        props.put("topic", Schemas.string("可选，咨询主题"));
        props.put("sessionId", Schemas.string("可选，Harness 会话 ID"));
        props.put("turnId", Schemas.string("可选，Harness Turn ID"));
        props.put("idempotencyKey", Schemas.string("可选，幂等键"));
        return new SimpleMcpTool(
                "create_booking",
                "创建咨询/倾诉预约（初始状态 PENDING）",
                Schemas.object(List.of("userId", "counselorId", "slotTime"), props),
                service::create);
    }

    @Bean
    public McpTool updateBookingStatusTool(BookingService service) {
        Map<String, Object> props = new LinkedHashMap<>();
        props.put("bookingId", Schemas.string("预约 ID"));
        props.put("targetStatus", Schemas.enumString("目标状态", BOOKING_STATUSES));
        props.put("reason", Schemas.string("可选，状态变更原因"));
        props.put("idempotencyKey", Schemas.string("可选，幂等键"));
        return new SimpleMcpTool(
                "update_booking_status",
                "按状态机更新预约状态（PENDING -> CONFIRMED -> COMPLETED / CANCELLED / NO_SHOW / EXPIRED）",
                Schemas.object(List.of("bookingId", "targetStatus"), props),
                service::updateStatus);
    }

    @Bean
    public McpTool getBookingTool(BookingService service) {
        Map<String, Object> props = new LinkedHashMap<>();
        props.put("bookingId", Schemas.string("预约 ID"));
        return new SimpleMcpTool(
                "get_booking",
                "查询单个预约",
                Schemas.object(List.of("bookingId"), props),
                service::get);
    }

    @Bean
    public McpTool listBookingsTool(BookingService service) {
        Map<String, Object> props = new LinkedHashMap<>();
        props.put("userId", Schemas.string("用户 ID"));
        props.put("status", Schemas.enumString("可选，按状态过滤", BOOKING_STATUSES));
        props.put("limit", Schemas.integer("返回条数上限", 1, 100, 20));
        return new SimpleMcpTool(
                "list_bookings",
                "按用户列出预约（可按状态过滤）",
                Schemas.object(List.of("userId"), props),
                service::list);
    }

    @Bean
    public McpTool reconcileBusinessStateTool(ReconciliationService reconciliation) {
        return new SimpleMcpTool(
                "reconcile_business_state",
                "执行一次业务对账与补偿：过期承诺/预约状态收敛、Outbox 重投，并返回对账报告",
                Schemas.object(List.of(), Map.of()),
                args -> reconciliation.reconcile("mcp_tool"));
    }

    @Bean
    public McpTool businessOverviewTool(
            CommitmentService commitments,
            BookingService bookings,
            OutboxService outbox) {
        return new SimpleMcpTool(
                "business_overview",
                "查看承诺、预约、Outbox 事件当前状态分布",
                Schemas.object(List.of(), Map.of()),
                args -> {
                    Map<String, Object> overview = new LinkedHashMap<>();
                    overview.put("commitments", commitments.statusCounts());
                    overview.put("bookings", bookings.statusCounts());
                    overview.put("outbox", outbox.stats());
                    return overview;
                });
    }
}
