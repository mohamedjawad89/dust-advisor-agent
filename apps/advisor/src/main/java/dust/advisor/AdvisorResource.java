package dust.advisor;

import org.jboss.resteasy.reactive.server.ServerExceptionMapper;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;

import io.smallrye.common.annotation.Blocking;
import io.vertx.ext.web.RoutingContext;
import jakarta.inject.Inject;
import jakarta.ws.rs.Consumes;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.POST;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.QueryParam;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;

/** The dashboard's API. SignIn has looked at every request before it comes here. */
@Path("/api")
@Blocking
@Produces(MediaType.APPLICATION_JSON)
public class AdvisorResource {
    @Inject
    Advisor advisor;
    @Inject
    ObjectMapper json;
    @Inject
    RoutingContext request;

    /** The clock and the schedule, and whether the caller may move the clock. */
    @GET
    @Path("session")
    public ObjectNode session() {
        return advisor.describe().put("presenter", request.<Caller>get(SignIn.CALLER).presenter());
    }

    /** Presenter only: moves the clock on to {"session_epoch": ..., "time": "11:00"}. */
    @POST
    @Path("clock")
    @Consumes(MediaType.APPLICATION_JSON)
    public ObjectNode clock(JsonNode body) {
        return advisor.move(body);
    }

    /** Presenter only: back to the start with a new epoch. Takes {"session_epoch": ...}. */
    @POST
    @Path("reset")
    @Consumes(MediaType.APPLICATION_JSON)
    public ObjectNode reset(JsonNode body) {
        return advisor.reset(body);
    }

    /** One moment: the live clock, or a view fixed with at and rule, for example ?at=11:00&rule=1.1 */
    @GET
    @Path("view")
    public ObjectNode view(@QueryParam("at") String at, @QueryParam("rule") String rule) {
        return advisor.view(at, rule);
    }

    /** One question to the assistant. The answer comes whole, after the check. */
    @POST
    @Path("ask")
    @Consumes(MediaType.APPLICATION_JSON)
    public ObjectNode ask(JsonNode body) {
        return advisor.ask(body, request.<Caller>get(SignIn.CALLER).name());
    }

    @GET
    @Path("assistant")
    public ObjectNode assistant() {
        return advisor.ready();
    }

    @ServerExceptionMapper
    Response refused(Refused e) {
        return Response.status(e.status).type(MediaType.APPLICATION_JSON).entity(json.createObjectNode().put("error", e.code).put("message", e.getMessage())).build();
    }
}
