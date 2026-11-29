package zhiwei.ontop;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import it.unibz.inf.ontop.answering.logging.QueryLogSink;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;

/** Return the completed reformulation only to its originating local request. */
public final class RequestQueryLogSink implements QueryLogSink {
    private static final ObjectMapper JSON = new ObjectMapper();

    @Override
    public void submit(String event) {
        String spool = System.getenv("FQMA_ONTOP_TRACE_DIR");
        if (spool == null || event.length() > 2097152) return;
        try {
            JsonNode record = JSON.readTree(event);
            if (!"query:all".equals(record.path("message").asText())) return;
            JsonNode payload = record.path("payload");
            String id = payload.path("httpHeaders").path("x-zhiwei-query-id").asText();
            if (!id.matches("[0-9a-f]{32}") || !payload.path("resultCount").isIntegralNumber()) return;
            Path directory = Path.of(spool, id);
            if (!Files.isDirectory(directory, LinkOption.NOFOLLOW_LINKS)) return;
            // The backend owns the directory and removes it at the end of the request.
            Path pending = Files.createTempFile(directory, "event-", ".tmp");
            try {
                Files.writeString(pending, event);
                Files.move(pending, directory.resolve("complete.json"), StandardCopyOption.ATOMIC_MOVE);
            } finally {
                Files.deleteIfExists(pending);
            }
        } catch (IOException ignored) {
            // Diagnostic delivery must never interrupt a database response.
        }
    }
}
