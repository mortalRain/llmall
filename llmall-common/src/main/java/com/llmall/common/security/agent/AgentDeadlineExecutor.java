package com.llmall.common.security.agent;

import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

/** Bounded waiting only. Callers must also cancel their owned underlying resources. */
public final class AgentDeadlineExecutor implements AutoCloseable {
    private final ThreadPoolExecutor workers;
    public AgentDeadlineExecutor(int size,int queue){
        AtomicInteger ids=new AtomicInteger();
        workers=new ThreadPoolExecutor(size,size,0,TimeUnit.MILLISECONDS,new ArrayBlockingQueue<>(queue),r->{
            Thread t=new Thread(r,"agent-f06-work-"+ids.incrementAndGet());t.setDaemon(true);return t;
        },new ThreadPoolExecutor.AbortPolicy());
    }
    public <T>T call(AgentDeadline deadline,Callable<T> action){
        return call(deadline,action,0);
    }
    /** Reserve is INSIDE the parent budget for returning an HTTP decision, never extra time. */
    public <T>T call(AgentDeadline deadline,Callable<T> action,long responseReserveMillis){
        if(responseReserveMillis<0||responseReserveMillis>=AgentDeadline.MAX_MILLIS)throw new IllegalArgumentException("Invalid response reserve");
        long reserve=TimeUnit.MILLISECONDS.toNanos(responseReserveMillis);
        deadline.check();Future<T> task;
        if(reserve>0&&deadline.remainingNanos()<=reserve)throw AgentDeadline.expired();
        try{task=workers.submit(()->{deadline.check();T value=action.call();deadline.check();return value;});}
        catch(RejectedExecutionException busy){throw AgentSecurityException.unavailable();}
        try{
            long wait=deadline.remainingNanos()-reserve;
            if(wait<=0)throw new TimeoutException();
            T value=task.get(wait,TimeUnit.NANOSECONDS);
            // A completed Future may return immediately even when the caller resumes too late.
            // Worker completion and caller adoption are separate deadline boundaries.
            deadline.check();
            return value;
        }
        catch(TimeoutException e){task.cancel(true);workers.purge();throw AgentDeadline.expired();}
        catch(InterruptedException e){task.cancel(true);workers.purge();Thread.currentThread().interrupt();throw AgentSecurityException.unavailable();}
        catch(ExecutionException e){if(e.getCause() instanceof AgentSecurityException)throw (AgentSecurityException)e.getCause();throw AgentSecurityException.unavailable();}
    }
    public int active(){return workers.getActiveCount();}
    @Override public void close(){workers.shutdownNow();}
}
