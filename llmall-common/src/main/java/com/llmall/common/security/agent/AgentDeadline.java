package com.llmall.common.security.agent;

import java.time.Clock;
import java.util.Objects;
import java.util.function.LongSupplier;

/** A verified wall-clock budget converted once to a process-local monotonic clock. */
public final class AgentDeadline {
    public static final long MAX_MILLIS=400;
    private final long issuedAtMillis,deadlineAtMillis,startedNanos,budgetNanos;
    private final LongSupplier ticker;
    private AgentDeadline(long issued,long end,long budget,LongSupplier ticker,long started){
        this.issuedAtMillis=issued;this.deadlineAtMillis=end;this.ticker=Objects.requireNonNull(ticker);
        this.startedNanos=started;this.budgetNanos=budget*1_000_000L;
    }
    public static AgentDeadline start(Clock clock){return start(clock,System.nanoTime());}
    public static AgentDeadline start(Clock clock,long entryNanos){
        long now=clock.millis(),remaining=MAX_MILLIS-(System.nanoTime()-entryNanos)/1_000_000L;
        if(remaining<=0||remaining>MAX_MILLIS)throw expired();
        return new AgentDeadline(now,Math.addExact(now,remaining),MAX_MILLIS,System::nanoTime,entryNanos);
    }
    public static AgentDeadline receive(long issued,long end,Clock clock,LongSupplier ticker,long maxSkewMillis){
        long started=ticker.getAsLong(),now=clock.millis();
        if(maxSkewMillis<0||maxSkewMillis>50||issued<0||end<=issued||end-issued>MAX_MILLIS||issued>now+maxSkewMillis)
            throw AgentSecurityException.invalid();
        long remaining=end-now-maxSkewMillis;
        if(remaining<=0)throw expired();
        if(remaining>MAX_MILLIS)throw AgentSecurityException.invalid();
        return new AgentDeadline(issued,end,remaining,ticker,started);
    }
    public long remainingNanos(){return Math.max(0,budgetNanos-(ticker.getAsLong()-startedNanos));}
    public long remainingMillis(){return remainingNanos()/1_000_000L;}
    public void check(){if(remainingNanos()<=0)throw expired();}
    public int timeoutMillis(){check();long ms=remainingMillis();if(ms<=0)throw expired();return (int)ms;}
    public long getIssuedAtMillis(){return issuedAtMillis;}
    public long getDeadlineAtMillis(){return deadlineAtMillis;}
    /** Export never restores locally consumed monotonic time after a wall-clock adjustment. */
    public long forwardingDeadlineMillis(Clock clock){check();return Math.min(deadlineAtMillis,clock.millis()+remainingMillis());}
    public static AgentSecurityException expired(){return new AgentSecurityException(504,"SOURCE_TIMEOUT");}
}
