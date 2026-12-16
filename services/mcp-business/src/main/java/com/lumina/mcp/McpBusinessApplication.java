package com.lumina.mcp;

import java.util.TimeZone;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.scheduling.annotation.EnableScheduling;

@SpringBootApplication
@EnableScheduling
public class McpBusinessApplication {

    public static void main(String[] args) {
        // 统一使用 UTC 处理 DATETIME(6)，客户端传入的 ISO-8601 带时区时间会被转换。
        TimeZone.setDefault(TimeZone.getTimeZone("UTC"));
        SpringApplication.run(McpBusinessApplication.class, args);
    }
}
