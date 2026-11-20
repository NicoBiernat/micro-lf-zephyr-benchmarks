socat -u UDP4-LISTEN:59072,fork STDOUT

# socat -u UDP4-LISTEN:59072,reuseaddr,fork SYSTEM:'cat >> ./logs/${SOCAT_PEERADDR}.log'
