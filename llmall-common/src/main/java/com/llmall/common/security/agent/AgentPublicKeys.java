package com.llmall.common.security.agent;

import org.springframework.core.io.Resource;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.security.spec.X509EncodedKeySpec;
import java.util.*;

/** Public verification material only; never fetch keys from token-controlled URLs. */
public final class AgentPublicKeys {
    private AgentPublicKeys(){}
    public static Map<String,PublicKey> load(Map<String,Resource> resources){
        Map<String,PublicKey> result=new HashMap<>();
        try{
            for(Map.Entry<String,Resource> e:resources.entrySet()){
                String protocol=e.getValue().getURL().getProtocol();
                if(!"file".equals(protocol))throw new IllegalArgumentException("Agent public keys must be external local files");
                byte[] bytes;
                try(java.io.InputStream in=e.getValue().getInputStream()){bytes=in.readNBytes(16385);}
                if(bytes.length>16384)throw new IllegalArgumentException("Agent public key too large");
                String pem=new String(bytes,StandardCharsets.US_ASCII).replace("-----BEGIN PUBLIC KEY-----","").replace("-----END PUBLIC KEY-----","").replaceAll("\\s","");
                result.put(e.getKey(),KeyFactory.getInstance("RSA").generatePublic(new X509EncodedKeySpec(Base64.getDecoder().decode(pem))));
            }
            return result;
        }catch(Exception failure){throw new IllegalArgumentException("Cannot load Agent public keys");}
    }
}
