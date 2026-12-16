package com.lumina.mcp.service;

import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.lumina.mcp.domain.BizException;
import com.lumina.mcp.util.Times;

/**
 * 对账与补偿：
 * 1. 过期承诺置为 EXPIRED；
 * 2. 过期未确认预约置为 EXPIRED，确认后未到场置为 NO_SHOW；
 * 3. 重放 Outbox 中待投递/失败事件（补偿投递）；
 * 4. 记录对账报告，便于审计与排查。
 */
@Service
public class ReconciliationService {

    private static final Logger log = LoggerFactory.getLogger(ReconciliationService.class);

    private final JdbcTemplate jdbc;
    private final ObjectMapper mapper;
    private final CommitmentService commitments;
    private final BookingService bookings;
    private final OutboxService outbox;
    private final OutboxPublisher publisher;

    public ReconciliationService(
            JdbcTemplate jdbc,
            ObjectMapper mapper,
            CommitmentService commitments,
            BookingService bookings,
            OutboxService outbox,
            OutboxPublisher publisher) {
        this.jdbc = jdbc;
        this.mapper = mapper;
        this.commitments = commitments;
        this.bookings = bookings;
        this.outbox = outbox;
        this.publisher = publisher;
    }

    @Scheduled(
            fixedDelayString = "${lumina.reconcile.fixed-delay-ms:30000}",
            initialDelayString = "${lumina.reconcile.initial-delay-ms:10000}")
    public void scheduledReconcile() {
        try {
            reconcile("scheduler");
        } catch (Exception ex) {
            log.warn("reconcile_failed error={}", ex.getMessage());
        }
    }

    public Map<String, Object> reconcile(String source) {
        Instant now = Instant.now();
        int expiredCommitments = 0;
        int skipped = 0;
        for (String id : commitments.findOverdueIds(now, 200)) {
            try {
                if (commitments.expireOverdue(id, now)) {
                    expiredCommitments++;
                }
            } catch (BizException ex) {
                skipped++;
            }
        }
        int reconciledBookings = 0;
        for (String id : bookings.findOverdueIds(now, 200)) {
            try {
                if (bookings.reconcileOverdue(id, now) != null) {
                    reconciledBookings++;
                }
            } catch (BizException ex) {
                skipped++;
            }
        }
        Map<String, Object> publish = publisher.publishBatch(100);
        Map<String, Object> report = new LinkedHashMap<>();
        report.put("reconciledAt", now.toString());
        report.put("source", source);
        report.put("expiredCommitments", expiredCommitments);
        report.put("reconciledBookings", reconciledBookings);
        report.put("skipped", skipped);
        report.put("outboxPublish", publish);
        report.put("commitments", commitments.statusCounts());
        report.put("bookings", bookings.statusCounts());
        report.put("outbox", outbox.stats());
        recordRun(source, report);
        return report;
    }

    private void recordRun(String source, Map<String, Object> report) {
        try {
            String json = mapper.writeValueAsString(report);
            jdbc.update(
                    "INSERT INTO reconciliation_runs(id, trigger_source, report_json, created_at) "
                            + "VALUES (?, ?, ?, ?)",
                    "rec_" + UUID.randomUUID().toString().replace("-", ""),
                    source,
                    json,
                    Times.ts(Instant.now()));
        } catch (Exception ex) {
            log.warn("reconcile_record_failed error={}", ex.getMessage());
        }
    }
}
