package com.lumina.mcp.config;

import org.springframework.amqp.core.Binding;
import org.springframework.amqp.core.BindingBuilder;
import org.springframework.amqp.core.Queue;
import org.springframework.amqp.core.TopicExchange;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * 业务事件交换机与审计队列：所有业务事件绑定到 lumina.business.audit 便于消费核对。
 */
@Configuration
public class RabbitConfig {

    public static final String EXCHANGE = "lumina.business.events";
    public static final String AUDIT_QUEUE = "lumina.business.audit";

    @Bean
    public TopicExchange businessEventsExchange() {
        return new TopicExchange(EXCHANGE, true, false);
    }

    @Bean
    public Queue businessAuditQueue() {
        return new Queue(AUDIT_QUEUE, true);
    }

    @Bean
    public Binding businessAuditBinding(Queue businessAuditQueue, TopicExchange businessEventsExchange) {
        return BindingBuilder.bind(businessAuditQueue).to(businessEventsExchange).with("#");
    }
}
