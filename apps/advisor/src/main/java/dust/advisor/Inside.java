package dust.advisor;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.function.Supplier;

import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import com.sun.net.httpserver.HttpServer;

import io.quarkus.runtime.ShutdownEvent;
import io.quarkus.runtime.StartupEvent;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.enterprise.event.Observes;

/**
 * A second port for the scripts of the install, which ask from inside the pod and have no sign-in. It always listens to the
 * own machine only, the sign-in proxy does not send anything here, and an answer holds fixed words and no data.
 */
@ApplicationScoped
class Inside {
    private static final Logger LOG = Logger.getLogger(Inside.class);
    private final Advisor advisor;
    private final Assistant assistant;
    private final int port;
    private HttpServer server;

    Inside(Advisor advisor, Assistant assistant, @ConfigProperty(name = "dust.inside-port") int port) {
        this.advisor = advisor;
        this.assistant = assistant;
        this.port = port;
    }

    void start(@Observes StartupEvent e) throws IOException {
        server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), port), 0);
        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        // the view of the present moment asks the tool server anew each time
        answer("/data", () -> {
            advisor.view(null, null);
            return "ok\n";
        });
        // whether the key that this service started with still opens the models: a line for each of the two
        answer("/models", () -> {
            List<String> said = assistant.probe();
            return "first: " + (said.isEmpty() ? "not_configured" : said.get(0)) + "\nsecond: " + (said.size() < 2 ? "not_configured" : said.get(1)) + "\n";
        });
        server.start();
    }

    void stop(@Observes ShutdownEvent e) {
        server.stop(0);
    }

    private void answer(String path, Supplier<String> what) {
        server.createContext(path, x -> {
            Thread.currentThread().setContextClassLoader(Inside.class.getClassLoader());   // Quarkus finds its settings by it
            int status = 200;
            String text;
            try {
                if (!x.getRequestURI().getRawPath().equals(path) || !x.getRequestMethod().equals("GET")) {
                    throw new Refused(404, "not_found", "");
                }
                text = what.get();
            } catch (Refused r) {
                status = r.status;
                text = r.code + "\n";
            } catch (RuntimeException r) {
                LOG.errorf("%s failed: %s", path, r.getClass().getName());
                status = 500;
                text = "failed\n";
            }
            byte[] bytes = text.getBytes(StandardCharsets.UTF_8);
            x.getResponseHeaders().set("Content-Type", "text/plain");
            x.sendResponseHeaders(status, bytes.length);
            x.getResponseBody().write(bytes);
            x.close();
        });
    }
}
