package dust.tools;

import java.util.List;

import org.eclipse.microprofile.config.inject.ConfigProperty;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;

import jakarta.annotation.PostConstruct;
import jakarta.enterprise.context.ApplicationScoped;
import jakarta.ws.rs.Consumes;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;

/** One address for all tools: a tool request of the contract in, a tool result of the contract out. */
@Path("/")
@ApplicationScoped
@Produces(MediaType.APPLICATION_JSON)
public class ToolResource {
    @ConfigProperty(name = "dust.rule-versions")
    List<String> ruleVersions;
    private Tools tools;

    @PostConstruct
    void load() {
        tools = Tools.load(ruleVersions);
    }

    void atStart(@jakarta.enterprise.event.Observes io.quarkus.runtime.StartupEvent e) {
        // makes the server read its data now: a broken file stops the start, not the first question
    }

    @GET
    @Path("scenario")
    public String scenario() {
        return tools.scenario().toString();
    }

    @POST
    @Path("call")
    @Consumes(MediaType.APPLICATION_JSON)
    public Response call(String body) {
        try {
            JsonNode request = SampleDay.JSON.readTree(body);
            return Response.ok(tools.call(request).toString()).build();
        } catch (JsonProcessingException e) {
            return refused("the body is not valid JSON");
        } catch (Tools.BadRequest e) {
            return refused(e.getMessage());
        }
    }

    private static Response refused(String message) {
        return Response.status(400).entity(SampleDay.JSON.createObjectNode().put("error", "bad_request").put("message", message).toString()).build();
    }
}
