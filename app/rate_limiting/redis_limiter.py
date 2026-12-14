"""Atomic team and per-API-key request/token buckets backed by Redis."""

from redis.asyncio import Redis
from app.rate_limiting.base import RateLimitDecision

# All per-key fields share a team hash, keeping the Lua operation in one Redis Cluster slot.
_CONSUME_SCRIPT = """
local tp=redis.call('TIME')
local now=tonumber(tp[1])+tonumber(tp[2])/1000000
local trpm,ttpm,requested=tonumber(ARGV[1]),tonumber(ARGV[2]),tonumber(ARGV[3])
local kid=ARGV[4]
local krpm,ktpm=tonumber(ARGV[5]) or trpm,tonumber(ARGV[6]) or ttpm
local function read(prefix,rpm,tpm)
 local v=redis.call('HMGET',KEYS[1],prefix..'rr',prefix..'ru',prefix..'tr',prefix..'tu')
 local rr,ru=tonumber(v[1]) or rpm,tonumber(v[2]) or now
 local tr,tu=tonumber(v[3]) or tpm,tonumber(v[4]) or now
 rr=math.min(rpm,rr+math.max(0,now-ru)*rpm/60)
 tr=math.min(tpm,tr+math.max(0,now-tu)*tpm/60)
 return rr,tr
end
local function save(prefix,rr,tr)
 redis.call('HSET',KEYS[1],prefix..'rr',rr,prefix..'ru',now,prefix..'tr',tr,prefix..'tu',now)
end
local trq,ttk=read('',trpm,ttpm)
local prefix,krq,ktk='',trq,ttk
if kid ~= '' then\n    prefix = 'key:' .. kid .. ':'\n    krq, ktk = read(prefix, krpm, ktpm)\nend
if requested>ttpm then return {0,60,'token_reservation_exceeds_window'} end
if requested>ktpm then return {0,60,'token_reservation_exceeds_key_window'} end
if trq<1 then return {0,math.max(1,math.ceil((1-trq)*60/trpm)),'requests'} end
if kid~='' and krq<1 then return {0,math.max(1,math.ceil((1-krq)*60/krpm)),'key_requests'} end
if ttk<requested then return {0,math.max(1,math.ceil((requested-ttk)*60/ttpm)),'tokens'} end
if kid ~= '' and ktk < requested then
    return {0, math.max(1, math.ceil((requested - ktk) * 60 / ktpm)), 'key_tokens'}
end  # noqa: E501
save('',trq-1,ttk-requested)
if kid~='' then save(prefix,krq-1,ktk-requested) end
redis.call('EXPIRE',KEYS[1],180)
return {1,0,'allowed'}
"""
_REFUND_SCRIPT = """
local tp=redis.call('TIME')
local now=tonumber(tp[1])+tonumber(tp[2])/1000000
local tpm,refund,kid=tonumber(ARGV[1]),tonumber(ARGV[2]),ARGV[3]
local kpm=tonumber(ARGV[4]) or tpm
local function put(prefix,limit)
 local v=redis.call('HMGET',KEYS[1],prefix..'tr',prefix..'tu')
 local tokens,updated=tonumber(v[1]) or limit,tonumber(v[2]) or now
 tokens=math.min(limit,tokens+math.max(0,now-updated)*limit/60)
 tokens=math.min(limit,tokens+refund)
 redis.call('HSET',KEYS[1],prefix..'tr',tokens,prefix..'tu',now)
end
put('',tpm)
if kid~='' then put('key:'..kid..':',kpm) end
redis.call('EXPIRE',KEYS[1],180)
return 1
"""


class RedisTokenBucketLimiter:
    """Atomically apply both aggregate team limits and an API-key sub-limit."""

    def __init__(self,redis:Redis,key_prefix:str="llm-gateway")->None:
        self._redis=redis
        self._key_prefix=key_prefix

    def _key(self,team_id:str)->str:
        return f"{self._key_prefix}:rate-limit:team:{team_id}"

    async def consume(
        self,*,team_id:str,requests_per_minute:int,tokens_per_minute:int,estimated_tokens:int,
        api_key_id:str|None=None,api_key_requests_per_minute:int|None=None,
        api_key_tokens_per_minute:int|None=None,
    )->RateLimitDecision:
        result=await self._redis.eval(
            _CONSUME_SCRIPT,1,self._key(team_id),requests_per_minute,tokens_per_minute,
            estimated_tokens,api_key_id or "",
            api_key_requests_per_minute or requests_per_minute,
            api_key_tokens_per_minute or tokens_per_minute,
        )
        allowed,retry_after,limit_type=result
        return RateLimitDecision(bool(int(allowed)),int(retry_after),str(limit_type))

    async def refund_tokens(
        self,*,team_id:str,tokens:int,tokens_per_minute:int,api_key_id:str|None=None,
        api_key_tokens_per_minute:int|None=None,
    )->None:
        if tokens <= 0:\n            return
        await self._redis.eval(
            _REFUND_SCRIPT,1,self._key(team_id),tokens_per_minute,tokens,api_key_id or "",
            api_key_tokens_per_minute or tokens_per_minute,
        )

    async def ping(self)->bool:
        return bool(await self._redis.ping())

    async def aclose(self)->None:
        await self._redis.aclose()
