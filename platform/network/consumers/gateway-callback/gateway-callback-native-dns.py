"""Private DNS-only typed authorization over installed c-ares 1.34.9."""
from __future__ import annotations
import concurrent.futures
import ctypes as ct
import ipaddress
import json
import re
import secrets
import socket
import sys

PTR,U16,U,INT,LEN,STR=(ct.c_void_p,ct.c_ushort,ct.c_uint,ct.c_int,ct.c_size_t,ct.c_char_p)

lib=ct.CDLL("libcares.so.2")
def bind(name,result,*args):
    f=getattr(lib,name)
    f.restype=result
    f.argtypes=args
    return f

version=bind("ares_version",STR,ct.POINTER(INT))
if version(None)!=b"1.34.9":
    raise RuntimeError("unverified_native_dns_abi")
# Values separately compiled and compared against installed ares_dns_record.h.
A,CNAME,AAAA,IN,ANSWER,QUERY,QR,TC,RD,NOERROR=1,5,28,1,1,0,1,4,8,0
KEY_A,KEY_CNAME,KEY_AAAA=101,501,2801
MAX_ALIASES,MAX_ANSWER=8,48
HOST=b"connectors.api.openai.com"
new_record=bind("ares_dns_record_create",INT,ct.POINTER(PTR),U16,U16,INT,INT)
add_question=bind("ares_dns_record_query_add",INT,PTR,STR,INT,INT)
write=bind("ares_dns_write",INT,PTR,ct.POINTER(PTR),ct.POINTER(LEN))
parse=bind("ares_dns_parse",INT,PTR,LEN,U,ct.POINTER(PTR))
destroy=bind("ares_dns_record_destroy",None,PTR)
free=bind("ares_free_string",None,PTR)
header_id=bind("ares_dns_record_get_id",U16,PTR)
header_flags=bind("ares_dns_record_get_flags",U16,PTR)
header_opcode=bind("ares_dns_record_get_opcode",INT,PTR)
header_rcode=bind("ares_dns_record_get_rcode",INT,PTR)
question_count=bind("ares_dns_record_query_cnt",LEN,PTR)
question=bind("ares_dns_record_query_get",INT,PTR,LEN,ct.POINTER(STR),ct.POINTER(INT),ct.POINTER(INT))
rr_count=bind("ares_dns_record_rr_cnt",LEN,PTR,INT)
rr_add=bind("ares_dns_record_rr_add",INT,ct.POINTER(PTR),PTR,INT,STR,INT,INT,U)
rr_get=bind("ares_dns_record_rr_get_const",PTR,PTR,INT,LEN)
rr_name=bind("ares_dns_rr_get_name",STR,PTR)
rr_class=bind("ares_dns_rr_get_class",INT,PTR)
rr_type=bind("ares_dns_rr_get_type",INT,PTR)
rr_ttl=bind("ares_dns_rr_get_ttl",U,PTR)
rr_addr=bind("ares_dns_rr_get_addr",PTR,PTR,INT)
rr_addr6=bind("ares_dns_rr_get_addr6",PTR,PTR,INT)
rr_str=bind("ares_dns_rr_get_str",STR,PTR,INT)
set_str=bind("ares_dns_rr_set_str",INT,PTR,INT,STR)
set_addr=bind("ares_dns_rr_set_addr",INT,PTR,INT,PTR)
set_addr6=bind("ares_dns_rr_set_addr6",INT,PTR,INT,PTR)

class DnsEvidenceError(ValueError):
    pass

def require(condition, code):
    if not condition:
        raise DnsEvidenceError(code)

def native(status, code):
    require(status==0,code)

def name(value):
    require(isinstance(value,bytes),"NATIVE_DNS_NAME_ABSENT")
    lower=value.lower().removesuffix(b".")
    require(0<len(lower)<=253 and all(
        re.fullmatch(rb"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",l)
        for l in lower.split(b".")
    ),"NATIVE_DNS_NAME_INVALID")
    return lower

def global_address(a):
    return a.is_global and not any((
        a.is_private,a.is_loopback,a.is_link_local,a.is_unspecified,a.is_multicast,a.is_reserved,
        isinstance(a,ipaddress.IPv6Address) and (a.ipv4_mapped or a.sixtofour or a.teredo),
    ))

def prove_answer(raw, wanted, ident, *, with_ttl=False):
    require(0<len(raw)<=65507,"DNS_DATAGRAM_LENGTH_INVALID")
    rec=PTR()
    buf=ct.create_string_buffer(raw)
    native(parse(buf,len(raw),0,ct.byref(rec)),"NATIVE_DNS_PARSE_REJECTED")
    try:
        require(header_id(rec)==ident and header_opcode(rec)==QUERY and header_flags(rec)&QR,
                "DNS_RESPONSE_NOT_BOUND_TO_QUERY")
        require(not header_flags(rec)&TC,"DNS_RESPONSE_TRUNCATED")
        require(header_rcode(rec)==NOERROR,"DNS_RESPONSE_RCODE_NOT_NOERROR")
        require(question_count(rec)==1,"DNS_QUESTION_COUNT_NOT_ONE")
        owner,qtype,qclass=STR(),INT(),INT()
        native(question(rec,0,ct.byref(owner),ct.byref(qtype),ct.byref(qclass)),"NATIVE_DNS_QUESTION_UNREADABLE")
        require((name(owner.value),qtype.value,qclass.value)==(HOST,wanted,IN),"DNS_QUESTION_OWNER_CLASS_TYPE_MISMATCH")
        count=rr_count(rec,ANSWER)
        require(0<count<=MAX_ANSWER,"DNS_ANSWER_SECTION_EMPTY_OR_EXCESSIVE")
        aliases={}
        terminals={}
        ttls=[]
        for ix in range(count):
            rr=rr_get(rec,ANSWER,ix)
            require(rr and rr_class(rr)==IN,"DNS_ANSWER_CLASS_NOT_IN")
            ttls.append(rr_ttl(rr))
            owner=name(rr_name(rr))
            k=rr_type(rr)
            if k==CNAME:
                nxt=name(rr_str(rr,KEY_CNAME))
                require(owner not in aliases,"DNS_CNAME_FORK_OR_DUPLICATE")
                aliases[owner]=nxt
            elif k==wanted:
                addr=rr_addr(rr,KEY_A) if k==A else rr_addr6(rr,KEY_AAAA)
                require(bool(addr),"NATIVE_DNS_ADDRESS_UNREADABLE")
                ip=ipaddress.ip_address(ct.string_at(addr,4 if k==A else 16))
                require(global_address(ip),"DNS_TERMINAL_ADDRESS_NOT_PUBLIC")
                terminals.setdefault(owner,[]).append(ip)
            else:
                raise DnsEvidenceError("DNS_ANSWER_UNEXPECTED_RECORD_TYPE")
        visited=set()
        terminal=HOST
        while terminal in aliases:
            require(terminal not in visited,"DNS_CNAME_CYCLE")
            require(len(visited)<MAX_ALIASES,"DNS_CNAME_CHAIN_TOO_LONG")
            visited.add(terminal)
            terminal=aliases[terminal]
        require(set(aliases)==visited,"DNS_CNAME_UNRELATED_TO_EXACT_QUESTION")
        require(set(terminals)=={terminal},"DNS_ADDRESS_RRSET_NOT_ONLY_EXACT_TERMINAL")
        require(terminal not in visited,"DNS_CNAME_CYCLE")
        out = (list(dict.fromkeys(terminals[terminal])),len(visited))
        return (*out, min(ttls)) if with_ttl else out
    finally:
        destroy(rec)

def make_message(ident,wanted,flags,rcode=NOERROR,owner=HOST,rows=()):
    """Compose a wire query or test fixture using the c-ares typed RR writer."""
    rec,buf,n=PTR(),PTR(),LEN()
    native(new_record(ct.byref(rec),ident,flags,QUERY,rcode),"NATIVE_CREATE_MESSAGE_FAILED")
    try:
        native(add_question(rec,owner,wanted,IN),"NATIVE_ADD_QUESTION_FAILED")
        for row in rows:
            key,k,value,cl,*ttl = row
            entry=PTR()
            native(rr_add(ct.byref(entry),rec,ANSWER,key,k,cl,ttl[0] if ttl else 45),"NATIVE_ADD_FIXTURE_RECORD_FAILED")
            if k==CNAME:
                native(set_str(entry,KEY_CNAME,value),"NATIVE_CNAME_FIXTURE_FAILED")
            else:
                packed=ct.create_string_buffer(ipaddress.ip_address(value).packed)
                native((set_addr(entry,KEY_A,packed) if k==A else set_addr6(entry,KEY_AAAA,packed)),
                       "NATIVE_ADDRESS_FIXTURE_FAILED")
        native(write(rec,ct.byref(buf),ct.byref(n)),"NATIVE_DNS_SERIALIZER_FAILED")
        return ct.string_at(buf,n.value)
    finally:
        if buf.value:free(buf)
        destroy(rec)

def fixture():
    ident=0x8124
    H=HOST; X=b"dns-alias.example"; Y=b"alias2.example"; B=b"unrelated.example"
    ar=(H,A,"8.8.8.8",IN); a6=(H,AAAA,"2606:4700::1111",IN)
    key=(H,CNAME,X,IN); nxt=(X,CNAME,Y,IN); arec=(Y,A,"1.1.1.1",IN)
    cases=[
        ("direct_A",A,(ar,),QR, NOERROR,H,ident,1,0),
        ("direct_AAAA",AAAA,(a6,),QR,NOERROR,H,ident,1,0),
        ("typed_alias_chain",A,(arec,nxt,key),QR,NOERROR,H,ident,1,2),
        ("wrong_question",A,(ar,),QR,NOERROR,B,ident,"DNS_QUESTION_OWNER_CLASS_TYPE_MISMATCH",0),
        ("wrong_id",A,(ar,),QR,NOERROR,H,ident+1,"DNS_RESPONSE_NOT_BOUND_TO_QUERY",0),
        ("fork",A,(key,(H,CNAME,Y,IN),arec),QR,NOERROR,H,ident,"DNS_CNAME_FORK_OR_DUPLICATE",0),
        ("cycle",A,(key,(X,CNAME,H,IN)),QR,NOERROR,H,ident,"DNS_CNAME_CYCLE",0),
        ("unrelated_alias",A,(ar,(X,CNAME,Y,IN)),QR,NOERROR,H,ident,"DNS_CNAME_UNRELATED_TO_EXACT_QUESTION",0),
        ("unrelated_addr",A,(ar,(B,A,"9.9.9.9",IN)),QR,NOERROR,H,ident,"DNS_ADDRESS_RRSET_NOT_ONLY_EXACT_TERMINAL",0),
        ("intermediate_address",A,(ar,key,(X,A,"9.9.9.9",IN)),QR,NOERROR,H,ident,"DNS_ADDRESS_RRSET_NOT_ONLY_EXACT_TERMINAL",0),
        ("private",A,((H,A,"10.0.0.1",IN),),QR,NOERROR,H,ident,"DNS_TERMINAL_ADDRESS_NOT_PUBLIC",0),
        ("multicast",A,((H,A,"224.0.0.1",IN),),QR,NOERROR,H,ident,"DNS_TERMINAL_ADDRESS_NOT_PUBLIC",0),
        ("mapped",AAAA,((H,AAAA,"::ffff:8.8.8.8",IN),),QR,NOERROR,H,ident,"DNS_TERMINAL_ADDRESS_NOT_PUBLIC",0),
        ("rcode",A,(),QR,2,H,ident,"DNS_RESPONSE_RCODE_NOT_NOERROR",0),
        ("truncated_flag",A,(ar,),QR|TC,NOERROR,H,ident,"DNS_RESPONSE_TRUNCATED",0),
        ("wrong_rr_family",A,(a6,),QR,NOERROR,H,ident,"DNS_ANSWER_UNEXPECTED_RECORD_TYPE",0),
    ]
    result=[]
    for label,k,rs,fl,rc,q,want_id,expect,hop in cases:
        wire=make_message(ident,k,fl,rc,q,rs)
        try:
            typed,depth=prove_answer(wire,k,want_id)
            assert isinstance(expect,int) and len(typed)==expect and depth==hop
        except DnsEvidenceError as e:
            assert str(e)==expect,(label,expect,str(e))
        result.append({"case":label,"nativeWireVerified":True,"expected":expect})
    wire=make_message(ident,A,QR,NOERROR,H,(ar,))
    try:prove_answer(wire[:-2],A,ident)
    except DnsEvidenceError as e:
        assert str(e)=="NATIVE_DNS_PARSE_REJECTED"
        result.append({"case":"wire_short_native_reject","nativeWireVerified":True,"expected":str(e)})
    else:raise AssertionError("truncated buffer accepted")
    return {"native":"c-ares-1.34.9","caseCount":len(result),"cases":result,"trafficGenerated":False}

def one(wanted):
    ident=secrets.randbits(16)
    query=make_message(ident,wanted,RD)
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as s:
        s.settimeout(2.0)
        s.connect(("127.0.0.1",53))
        s.sendall(query)
        buf,_,flags,peer=s.recvmsg(65535)
        require(not flags&socket.MSG_TRUNC,"DNS_DATAGRAM_LOCAL_TRUNCATION")
        # Connected UDP checks source addr/port at the kernel; reject explicit mismatch too.
        require(not peer or peer[:2]==("127.0.0.1",53),"DNS_RESPONSE_NOT_FORMAL_LOOPBACK")
    return prove_answer(buf,wanted,ident,with_ttl=True)

def main():
    if sys.argv[1:]==["fixture"]:
        print(json.dumps(fixture(),sort_keys=True))
        return 0
    if sys.argv[1:]!=["formal_private_pipe"]:
        raise SystemExit(2)
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
            a=workers.submit(one,A)
            b=workers.submit(one,AAAA)
            addrs4,depth4,ttl4=a.result()
            addrs6,depth6,ttl6=b.result()
        # Only the supervisor's private inherited pipe receives these numeric values.
        print(json.dumps({"v4":[str(x) for x in addrs4],"v6":[str(x) for x in addrs6],
                          "v4CnameDepth":depth4,"v6CnameDepth":depth6,"minimumTtl":min(ttl4,ttl6),"native":"c-ares-1.34.9"}))
    except (DnsEvidenceError,OSError) as e:
        print(json.dumps({"failure":str(e) if isinstance(e,DnsEvidenceError) else type(e).__name__}))
        return 1
    return 0

if __name__=="__main__":
    raise SystemExit(main())
