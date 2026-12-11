"""Keep the rotating Threads token encrypted in the public repository."""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from dotenv import dotenv_values, set_key

ROOT=Path(__file__).resolve().parent
STATE=ROOT/'config/threads-auth.enc'
AAD=b'sallim-threads-auth-v1'
KEY_NAME='THREADS_TOKEN_ENCRYPTION_KEY'
FIELDS=('THREADS_ACCESS_TOKEN','THREADS_USER_ID','THREADS_TOKEN_EXPIRES_AT','THREADS_TOKEN_REFRESHED_AT')


def key_bytes(value=None):
    value=value or os.environ.get(KEY_NAME,'')
    try:key=base64.urlsafe_b64decode(value.encode('ascii'))
    except Exception as exc:raise ValueError('토큰 암호화 키를 읽을 수 없습니다.') from exc
    if len(key)!=32:raise ValueError('토큰 암호화 키 길이가 올바르지 않습니다.')
    return key


def read_state(path=STATE, key=None):
    envelope=json.loads(Path(path).read_text(encoding='utf-8'))
    nonce=base64.urlsafe_b64decode(envelope['nonce'])
    ciphertext=base64.urlsafe_b64decode(envelope['ciphertext'])
    raw=AESGCM(key_bytes(key)).decrypt(nonce,ciphertext,AAD)
    value=json.loads(raw)
    if any(not value.get(name) for name in FIELDS):
        raise ValueError('Threads 인증 상태에 필요한 값이 없습니다.')
    return {name:str(value[name]) for name in FIELDS}


def write_state(value, path=STATE, key=None):
    if any(not value.get(name) for name in FIELDS):
        raise ValueError('Threads 인증 상태에 필요한 값이 없습니다.')
    nonce=secrets.token_bytes(12)
    encrypted=AESGCM(key_bytes(key)).encrypt(nonce,json.dumps({k:str(value[k]) for k in FIELDS},separators=(',',':')).encode(),AAD)
    envelope={'version':1,'nonce':base64.urlsafe_b64encode(nonce).decode(),'ciphertext':base64.urlsafe_b64encode(encrypted).decode()}
    target=Path(path);target.parent.mkdir(parents=True,exist_ok=True)
    temp=target.with_suffix('.tmp');temp.write_text(json.dumps(envelope,separators=(',',':'))+'\n',encoding='utf-8')
    temp.chmod(0o600);temp.replace(target);target.chmod(0o600)


def local_values():
    values=dotenv_values(ROOT/'.env')
    result={name:str(values.get(name) or os.environ.get(name) or '') for name in FIELDS}
    if not result['THREADS_TOKEN_REFRESHED_AT']:
        result['THREADS_TOKEN_REFRESHED_AT']='0'
    if any(not result.get(name) for name in FIELDS):
        raise ValueError('Threads 인증 값이 부족합니다.')
    return result


def restore():
    value=read_state() if STATE.exists() else local_values()
    env_file=ROOT/'.env'
    if not env_file.exists():env_file.touch(mode=0o600)
    os.chmod(env_file,0o600)
    for name in FIELDS:set_key(str(env_file),name,value[name])
    github_env=os.environ.get('GITHUB_ENV')
    if github_env:
        # Rotated long-lived tokens are not GitHub secrets; mask them before
        # writing to GITHUB_ENV so later Actions step diagnostics cannot expose them.
        for name in FIELDS:
            print(f'::add-mask::{value[name]}')
        with open(github_env,'a',encoding='utf-8') as out:
            for name in FIELDS:out.write(f'{name}={value[name]}\n')
    return value


def rotate():
    # The normal policy skips refreshes while a token has more than seven
    # days left. Temporarily lower only the in-memory threshold to force one
    # rotation; the successful refresh writes the real expiry back to .env.
    os.environ['THREADS_TOKEN_EXPIRES_AT']=str(int(time.time()+6*86400))
    os.environ['THREADS_TOKEN_REFRESHED_AT']='0'
    from threads_api import ThreadsClient
    client=ThreadsClient()
    client.refresh_if_needed()


def persist():
    value=local_values()
    if STATE.exists() and read_state()==value:return False
    write_state(value)
    return True


def seed(key_file):
    key=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode('ascii')
    target=Path(key_file);target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(key,encoding='ascii');target.chmod(0o600)
    write_state(local_values(),key=key)


if __name__=='__main__':
    parser=argparse.ArgumentParser();group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--restore',action='store_true');group.add_argument('--persist',action='store_true');group.add_argument('--seed',action='store_true');group.add_argument('--rotate',action='store_true')
    parser.add_argument('--key-file');args=parser.parse_args()
    if args.seed:
        if not args.key_file:parser.error('--seed requires --key-file')
        seed(args.key_file);print('암호화된 Threads 인증 상태를 만들었습니다.')
    elif args.restore:
        restore();print('Threads 인증 상태를 안전하게 복원했습니다.')
    elif args.rotate:
        rotate();print('Threads 인증 토큰을 갱신했습니다.')
    elif persist():print('갱신된 Threads 인증 상태를 암호화했습니다.')
    else:print('Threads 인증 상태 변경 없음')
