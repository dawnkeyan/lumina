package com.lumina.mcp.service;

import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.amqp.core.MessageProperties;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import com.lumina.mcp.service.OutboxService.OutboxEvent;

/**
 * Outbox 发布器：定时扫描待投递事件，失败按指数退避重试，超过上限标记 DEAD（补偿）。
 */
@Component
public class OutboxPublisher {

    private static final Logger log = LoggerFactory.getLogger(OutboxPublisher.class);

    private final OutboxService outbox;
    private final RabbitTemplate rabbitTemplate;
    private final String exchange;
    private final int batchSize;

    public OutboxPublisher(
            OutboxService outbox,
            RabbitTemplate rabbitTemplate,
            @Value("${lumina.outbox.exchange:lumina.business.events}") String exchange,
            @Value("${lumina.outbox.batch-size:20}") int batchSize) {
        this.outbox = outbox;
        this.rabbitTemplate = rabbitTemplate;
        this.exchange = exchange;
        this.batchSize = batchSize;
    }

    @Scheduled(
            fixedDelayString = "${lumina.outbox.poll-interval-ms:3000}",
            initialDelayString = "${lumina.outbox.initial-delay-ms:5000}")
    public void scheduledPublish() {
        try {
            publishBatch(batchSize);
        } catch (Exception ex) {
            log.warn("outbox_scheduled_publish_error error={}", ex.getMessage());
        }
    }

    public Map<String, Object> publishBatch(int limit) {
        List<OutboxEvent> events = outbox.findDue(limit);
        int published = 0;
        int failed = 0;
        for (OutboxEvent event : events) {
            try {
                MessageProperties properties = new MessageProperties();
                properties.setContentType(MessageProperties.CONTENT_TYPE_JSON);
                properties.setContentEncoding("UTF-8");
                properties.setMessageId(event.id());
                properties.setDeliveryMode(MessageDeliveryMode.PERSISTENT);
                Message message = new Message(event.payloadJson().getBytes(StandardCharsets.UTF_8), properties);
                rabbitTemplate.send(exchange, event.eventType(), message);
                outbox.markPublished(event.id());
                published++;
            } catch (Exception ex) {
                outbox.markFailed(event.id(), ex.getMessage(), event.attempts());
                failed++;
                log.warn(
                        "outbox_publish_failed id={} event={} error={}",
                        event.id(),
                        event.eventType(),
                        ex.getMessage());
            }
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("scanned", events.size());
        result.put("published", published);
        result.put("failed", failed);
        return result;
    }
}
