import os
import json
import time
import socket
from datetime import datetime, timezone
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# Network Request များအတွက် Timeout စက္ကန့် ၆၀ သတ်မှတ်ခြင်း (TimeoutError ကာကွယ်ရန်)
socket.setdefaulttimeout(60)

SCOPES = ['https://www.googleapis.com/auth/drive']
STATE_FILE = 'state.json'

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, 'r') as f:
                return json.load(f)
        except Exception:
            pass
    return {"status": "RUNNING", "quota_hit_time": None}

def save_state(state):
    with open(STATE_FILE, 'w') as f:
        json.dump(state, f, indent=2)

def get_drive_service():
    token_data = os.environ.get('GDRIVE_TOKEN')
    if not token_data:
        raise ValueError("❌ အမှား: GDRIVE_TOKEN secret ရှာမတွေ့ပါ။")

    creds_info = json.loads(token_data)
    creds = Credentials.from_authorized_user_info(creds_info, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            raise Exception("❌ Token သက်တမ်းကုန်သွားပါပြီ။ စက်ထဲတွင် token.json အသစ်ပြန်ထုတ်ပြီး GDRIVE_TOKEN secret တွင် ပြန်ထည့်ပါ။")

    return build('drive', 'v3', credentials=creds)

def get_existing_items_in_destination(service, destination_folder_id):
    if not destination_folder_id:
        return {}
    existing_items = {}
    try:
        query = f"'{destination_folder_id}' in parents and trashed = false"
        page_token = None
        while True:
            results = service.files().list(
                q=query, 
                fields="nextPageToken, files(id, name)", 
                pageSize=1000,
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True
            ).execute()
            
            items = results.get('files', [])
            for item in items:
                existing_items[item['name']] = item['id']
                
            page_token = results.get('nextPageToken', None)
            if not page_token:
                break
    except Exception as error:
        print(f'Destination စစ်ဆေးစဉ် အမှားအယွင်းဖြစ်ပါသည်: {error}')
    return existing_items

def create_destination_folder(service, name, parent_id):
    file_metadata = {
        'name': name,
        'mimeType': 'application/vnd.google-apps.folder',
        'parents': [parent_id]
    }
    for attempt in range(3):
        try:
            folder = service.files().create(
                body=file_metadata, 
                fields='id', 
                supportsAllDrives=True
            ).execute()
            return folder.get('id')
        except Exception as error:
            print(f"Folder ဆောက်ရာတွင် အဆင်မပြေပါ ({attempt+1}/3): {error}")
            time.sleep(3)
    return None

def copy_file_with_retry(service, item_id, target_file_name, destination_folder_id, max_retries=3):
    """ ဖိုင်ကူးစဉ် Timeout ဖြစ်ပါက အလိုအလျောက် ပြန်ကူးပေးသည့် function """
    copied_file_metadata = {
        'name': target_file_name,
        'parents': [destination_folder_id]
    }
    
    for attempt in range(1, max_retries + 1):
        try:
            service.files().copy(
                fileId=item_id, 
                body=copied_file_metadata,
                supportsAllDrives=True
            ).execute()
            print(f"အောင်မြင်စွာ ကော်ပီကူးပြီးပါပြီ - {target_file_name}")
            time.sleep(0.5)
            return "SUCCESS"
        except HttpError as e:
            if e.resp.status == 403:
                print(f"\n[Error 403] Quota / Limit (750 GB) ပြည့်သွားပါပြီ သို့မဟုတ် ခွင့်ပြုချက်မရှိပါ။")
                return "QUOTA_EXCEEDED"
            print(f"⚠️ HttpError ဖြစ်ပွားပါသည် ({attempt}/{max_retries}): {e}")
        except Exception as e:
            print(f"⚠️ Network/Timeout Error ဖြစ်ပွားပါသည် ({attempt}/{max_retries}): {e}")
        
        if attempt < max_retries:
            print("   အင်တာနက်လိုင်း ခဏစောင့်ပြီး ပြန်လည်ကြိုးစားနေပါသည်...")
            time.sleep(5)
            
    print(f"❌ ဖိုင် '{target_file_name}' ကို {max_retries} ကြိမ်အထိ ကူးမရပါသဖြင့် ကျော်လိုက်ပါသည်။")
    return "SKIPPED_ERROR"

def copy_recursive(service, source_folder_id, destination_folder_id, check_folder_id=None):
    existing_items = get_existing_items_in_destination(service, destination_folder_id)
    check_items = get_existing_items_in_destination(service, check_folder_id) if check_folder_id else {}
    
    query = f"'{source_folder_id}' in parents and trashed = false"
    page_token = None
    
    while True:
        try:
            results = service.files().list(
                q=query, 
                fields="nextPageToken, files(id, name, mimeType, shortcutDetails)", 
                pageSize=1000,
                pageToken=page_token,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True
            ).execute()
        except Exception as e:
            print(f"ရင်းမြစ်ဖိုင်စာရင်း ဆွဲထုတ်ရာတွင် အမှားအယွင်းရှိပါသည်: {e}")
            time.sleep(5)
            continue

        items = results.get('files', [])
        
        for item in items:
            item_id = item['id']
            item_name = item['name']
            item_type = item['mimeType']
            
            # Google Drive Shortcut ဖြစ်နေပါက Target ID သို့ ပြောင်းရန်
            if item_type == 'application/vnd.google-apps.shortcut':
                shortcut_details = item.get('shortcutDetails', {})
                item_id = shortcut_details.get('targetId', item_id)
                item_type = shortcut_details.get('targetMimeType', item_type)

            # Folder ဖြစ်နေပါက
            if item_type == 'application/vnd.google-apps.folder':
                if item_name in existing_items:
                    target_sub_folder_id = existing_items[item_name]
                    print(f"\n[Folder ရှိပြီးသား] '{item_name}' ထဲသို့ ဆက်လက်ဝင်ရောက်နေသည်...")
                else:
                    target_sub_folder_id = create_destination_folder(service, item_name, destination_folder_id)
                    print(f"\n[Folder အသစ်ဆောက်သည်] '{item_name}' ကို တည်ဆောက်ပြီးပါပြီ။")
                
                target_check_sub_folder_id = check_items.get(item_name)

                if target_sub_folder_id:
                    status = copy_recursive(service, item_id, target_sub_folder_id, target_check_sub_folder_id)
                    if status == "QUOTA_EXCEEDED":
                        return "QUOTA_EXCEEDED"
            
            # ဖိုင် ဖြစ်နေပါက
            else:
                target_file_name = item_name
                
                if target_file_name in check_items:
                    print(f"Skipped (တတိယ Folder ထဲတွင် ရှိပြီးသားဖြစ်၍) - {item_name}")
                    continue

                if target_file_name in existing_items:
                    print(f"Skipped (ရှိပြီးသားဖြစ်၍) - {item_name}")
                    continue
                
                status = copy_file_with_retry(service, item_id, target_file_name, destination_folder_id)
                if status == "QUOTA_EXCEEDED":
                    return "QUOTA_EXCEEDED"
        
        page_token = results.get('nextPageToken', None)
        if not page_token:
            break
            
    return "COMPLETED"

if __name__ == '__main__':
    state = load_state()
    now_ts = datetime.now(timezone.utc).timestamp()

    # ၁။ ဖိုင်အားလုံး ကူးပြီးသားဖြစ်ပါက ဆက်မ Run တော့ပါ
    if state.get("status") == "COMPLETED":
        print("🎉 ဖိုင်အားလုံး ကူးယူပြီးစီးပြီးဖြစ်ပါသည်။ ထပ်မံ Run ရန် မလိုအပ်တော့ပါ။")
        exit(0)

    # ၂။ 750 GB Quota ပြည့်ထားပါက ၂၅ နာရီ ပြည့်/မပြည့် စစ်ဆေးခြင်း
    if state.get("status") == "QUOTA_EXCEEDED" and state.get("quota_hit_time"):
        elapsed_hours = (now_ts - state["quota_hit_time"]) / 3600.0
        if elapsed_hours < 25.0:
            remaining = 25.0 - elapsed_hours
            print(f"⏳ 750 GB Limit ပြည့်ထားပါသည်။ နောက်ထပ် {remaining:.2f} နာရီ (စုစုပေါင်း ၂၅ နာရီ) ပြည့်မှ ပြန်လည်စတင်ပါမည်။")
            exit(0)
        else:
            print("✅ ၂၅ နာရီ ပြည့်သွားပြီဖြစ်၍ ကော်ပီကူးယူခြင်း ပြန်လည်စတင်ပါမည်။")

    SOURCE_FOLDER_ID = os.environ.get('SOURCE_FOLDER_ID')
    DESTINATION_FOLDER_ID = os.environ.get('DESTINATION_FOLDER_ID')
    CHECK_FOLDER_ID = os.environ.get('CHECK_FOLDER_ID', '')

    if not SOURCE_FOLDER_ID or not DESTINATION_FOLDER_ID:
        print("❌ အမှား: SOURCE_FOLDER_ID သို့မဟုတ် DESTINATION_FOLDER_ID Secret ထည့်ရန် ကျန်ခဲ့ပါသည်။")
        exit(1)

    service = get_drive_service()
    print("--- [GitHub Actions] ကော်ပီကူးယူခြင်း စတင်နေပါပြီ ---")
    
    final_status = copy_recursive(service, SOURCE_FOLDER_ID, DESTINATION_FOLDER_ID, CHECK_FOLDER_ID)

    if final_status == "QUOTA_EXCEEDED":
        state["status"] = "QUOTA_EXCEEDED"
        state["quota_hit_time"] = datetime.now(timezone.utc).timestamp()
        save_state(state)
        print("\n🛑 750 GB Limit ပြည့်သွားပါပြီ။ ယခုအချိန်မှစ၍ ၂၅ နာရီကြာမှ ပြန်လည်ကူးယူပါမည်။")
    elif final_status == "COMPLETED":
        state["status"] = "COMPLETED"
        state["quota_hit_time"] = None
        save_state(state)
        print("\n🎉🎉 လုပ်ငန်းစဉ် အားလုံး အောင်မြင်စွာ ပြီးဆုံးပါပြီ။ နောက်ပိုင်းတွင် ဆက်လက် Run တော့မည်မဟုတ်ပါ။ 🎉🎉")
