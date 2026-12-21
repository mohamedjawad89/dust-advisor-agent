package dust.advisor;

import java.io.IOException;
import java.io.InputStream;
import java.net.http.HttpClient;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

import javax.net.ssl.SSLContext;
import javax.net.ssl.TrustManagerFactory;

import org.eclipse.microprofile.config.inject.ConfigProperty;
import org.jboss.logging.Logger;

import com.fasterxml.jackson.databind.ObjectMapper;

import jakarta.enterprise.context.ApplicationScoped;
import jakarta.enterprise.inject.Produces;
import jakarta.inject.Singleton;

/** Makes the assistant from the settings. Without a model it still starts, and says that it is not ready. */
@ApplicationScoped
class Models {
    private static final Logger LOG = Logger.getLogger(Models.class);
    @ConfigProperty(name = "advisor.endpoint")
    Optional<String> endpoint;
    @ConfigProperty(name = "advisor.key")
    Optional<String> key;
    @ConfigProperty(name = "advisor.model")
    Optional<String> model;
    @ConfigProperty(name = "advisor.model.label")
    Optional<String> label;
    @ConfigProperty(name = "advisor.fallback.endpoint")
    Optional<String> fallbackEndpoint;
    @ConfigProperty(name = "advisor.fallback.key")
    Optional<String> fallbackKey;
    @ConfigProperty(name = "advisor.fallback.model")
    Optional<String> fallbackModel;
    @ConfigProperty(name = "advisor.fallback.label")
    Optional<String> fallbackLabel;
    @ConfigProperty(name = "advisor.ca-file")
    Optional<String> caFile;
    @ConfigProperty(name = "advisor.limit.total")
    Duration total;
    @ConfigProperty(name = "advisor.limit.first")
    Duration first;
    @ConfigProperty(name = "advisor.limit.second")
    Duration second;

    @Produces
    @Singleton
    Assistant assistant(ObjectMapper json) {
        List<Model> models = new ArrayList<>();
        HttpClient http = client(caFile);
        add(models, http, json, endpoint, key, model, label);
        if (!models.isEmpty()) {
            add(models, http, json, fallbackEndpoint, fallbackKey, fallbackModel, fallbackLabel);
        }
        if (models.isEmpty()) {
            LOG.warn("no model is set, so the assistant is not ready");
        }
        return new Assistant(json, models, new Assistant.Limits(total, first, second));
    }

    private static void add(List<Model> models, HttpClient http, ObjectMapper json, Optional<String> endpoint, Optional<String> key, Optional<String> model, Optional<String> label) {
        if (endpoint.isPresent() && key.isPresent() && model.isPresent()) {
            models.add(new Model(http, json, endpoint.get(), key.get().strip(), model.get(), label.orElse(model.get())));
        }
    }

    /** No redirect, no proxy, no sign-in of its own, and with a file of authorities only those. */
    static HttpClient client(Optional<String> caFile) {
        HttpClient.Builder b = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).followRedirects(HttpClient.Redirect.NEVER).proxy(HttpClient.Builder.NO_PROXY).connectTimeout(Duration.ofSeconds(5));
        if (caFile.isPresent()) {
            try (InputStream in = Files.newInputStream(Path.of(caFile.get()))) {
                KeyStore store = KeyStore.getInstance(KeyStore.getDefaultType());
                store.load(null, null);
                for (Certificate c : CertificateFactory.getInstance("X.509").generateCertificates(in)) {
                    store.setCertificateEntry("ca" + store.size(), c);
                }
                if (store.size() == 0) {
                    throw new IllegalStateException("there is no certificate in the file of advisor.ca-file");
                }
                TrustManagerFactory trust = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
                trust.init(store);
                SSLContext tls = SSLContext.getInstance("TLS");
                tls.init(null, trust.getTrustManagers(), null);
                b.sslContext(tls);
            } catch (IOException | GeneralSecurityException e) {
                throw new IllegalStateException("the file of advisor.ca-file cannot be used", e);
            }
        }
        return b.build();
    }
}
