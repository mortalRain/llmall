package com.llmall.common.security.agent;

/** F10: new error binding; exhausted budget can never become retryable. */
public final class AgentToolFailure {
    public enum Status {FAILED,UNKNOWN}
    public enum Dispatch {NOT_SENT,REJECTED,MAY_HAVE_EXECUTED}
    private final Status status;
    private final Dispatch dispatch;
    private final AgentErrorResponse error;
    public AgentToolFailure(Status status,Dispatch dispatch,AgentErrorResponse error){
        if(status==null||dispatch==null||error==null||(status==Status.UNKNOWN&&dispatch!=Dispatch.MAY_HAVE_EXECUTED)
                ||error.isRetryable())throw new IllegalArgumentException("Invalid Agent failure");
        this.status=status;this.dispatch=dispatch;this.error=error;
    }
    public Status getStatus(){return status;} public Dispatch getDispatch(){return dispatch;}
    public AgentErrorResponse getError(){return error;}
}
