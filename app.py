"""
FOOD RUSH - Professional Food Delivery Web Application
Flask Backend with Supabase Integration
"""

import os
import uuid
import json
import logging
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, render_template, request, jsonify, session
from flask_cors import CORS
from supabase import create_client, Client
from dotenv import load_dotenv
import requests

# Load environment variables
load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize Flask app
app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY', 'dev-secret-key-change-in-production')
app.config['SESSION_COOKIE_SECURE'] = os.getenv('FLASK_ENV') == 'production'
app.config['SESSION_COOKIE_HTTPONLY'] = True
CORS(app, supports_credentials=True)

# Supabase configuration
SUPABASE_URL = os.getenv('SUPABASE_URL')
SUPABASE_KEY = os.getenv('SUPABASE_KEY')
SUPABASE_SERVICE_KEY = os.getenv('SUPABASE_SERVICE_KEY', SUPABASE_KEY)

if not SUPABASE_URL or not SUPABASE_KEY:
    raise ValueError("SUPABASE_URL and SUPABASE_KEY must be set in environment variables")

# Initialize Supabase client
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
supabase_admin: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

# ============================================================
# AUTH DECORATORS
# ============================================================

def require_auth(f):
    """Decorator to check if user is authenticated"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        auth_header = request.headers.get('Authorization')
        if not auth_header:
            return jsonify({'success': False, 'message': 'Authentication required'}), 401
        
        try:
            # Extract token
            token = auth_header.replace('Bearer ', '')
            # Verify token with Supabase
            user = supabase.auth.get_user(token)
            if not user:
                return jsonify({'success': False, 'message': 'Invalid or expired token'}), 401
            request.user = user
            request.user_id = user.user.id
            return f(*args, **kwargs)
        except Exception as e:
            logger.error(f"Auth error: {str(e)}")
            return jsonify({'success': False, 'message': 'Authentication failed'}), 401
    return decorated_function

def require_admin(f):
    """Decorator to check if user is admin"""
    @wraps(f)
    @require_auth
    def decorated_function(*args, **kwargs):
        try:
            # Check if user is in admin_users table
            response = supabase_admin.table('admin_users').select('user_id').eq('user_id', request.user_id).execute()
            if not response.data:
                return jsonify({'success': False, 'message': 'Admin access required'}), 403
            return f(*args, **kwargs)
        except Exception as e:
            logger.error(f"Admin check error: {str(e)}")
            return jsonify({'success': False, 'message': 'Admin verification failed'}), 500
    return decorated_function

# ============================================================
# HELPER FUNCTIONS
# ============================================================

def generate_order_number():
    """Generate a unique order number"""
    now = datetime.now()
    return f"FP-{now.strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"

def calculate_order_total(items, delivery_fee=0, coupon_code=None):
    """Calculate order total from items"""
    subtotal = sum(item.get('price', 0) * item.get('quantity', 0) for item in items)
    discount_amount = 0
    tax_amount = subtotal * 0.0  # No tax for now
    
    if coupon_code:
        try:
            coupon = supabase_admin.table('coupons').select('*').eq('code', coupon_code.upper()).eq('is_active', True).execute()
            if coupon.data:
                coupon_data = coupon.data[0]
                if coupon_data['expiry_date'] > datetime.now().isoformat():
                    if coupon_data['discount_type'] == 'percentage':
                        discount_amount = min(
                            (subtotal * coupon_data['discount_value'] / 100),
                            coupon_data.get('max_discount_amount', float('inf'))
                        )
                    else:  # fixed
                        discount_amount = min(
                            coupon_data['discount_value'],
                            subtotal
                        )
                    # Check minimum order
                    if subtotal < coupon_data.get('minimum_order_amount', 0):
                        discount_amount = 0
        except Exception as e:
            logger.error(f"Coupon validation error: {str(e)}")
    
    total = subtotal + delivery_fee - discount_amount + tax_amount
    return {
        'subtotal': round(subtotal, 2),
        'delivery_fee': round(delivery_fee, 2),
        'discount_amount': round(discount_amount, 2),
        'tax_amount': round(tax_amount, 2),
        'total': round(total, 2)
    }

# ============================================================
# ROUTES - Frontend
# ============================================================

@app.route('/')
def index():
    """Serve the main application"""
    return render_template('index.html')

@app.route('/admin')
def admin_panel():
    """Admin panel route (handled by JavaScript)"""
    return render_template('index.html')

# ============================================================
# API - Health Check
# ============================================================

@app.route('/api/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    return jsonify({
        'success': True,
        'status': 'healthy',
        'timestamp': datetime.now().isoformat(),
        'version': '1.0.0'
    })

# ============================================================
# API - Authentication
# ============================================================

@app.route('/api/auth/register', methods=['POST'])
def register():
    """Register a new user"""
    try:
        data = request.get_json(silent=True) or {}

        email = str(data.get('email', '')).strip().lower()
        password = str(data.get('password', ''))
        full_name = str(data.get('full_name', '')).strip()
        phone = str(data.get('phone', '')).strip()

        if not email:
            return jsonify({
                'success': False,
                'message': 'Email is required'
            }), 400

        if not password:
            return jsonify({
                'success': False,
                'message': 'Password is required'
            }), 400

        if len(password) < 6:
            return jsonify({
                'success': False,
                'message': 'Password must be at least 6 characters'
            }), 400

        # Register user with Supabase Auth
        response = supabase.auth.sign_up({
            'email': email,
            'password': password
        })

        if not response.user:
            return jsonify({
                'success': False,
                'message': 'Unable to create account'
            }), 400

        user_id = response.user.id

        # Create user profile using service-role client
        profile_data = {
            'id': user_id,
            'full_name': full_name or email.split('@')[0],
            'phone': phone or None,
            'created_at': datetime.now().isoformat()
        }

        try:
            supabase_admin.table('profiles').upsert(
                profile_data,
                on_conflict='id'
            ).execute()

            logger.info(f"Profile created for user: {user_id}")

        except Exception as profile_error:
            logger.error(
                f"Profile creation error: {str(profile_error)}"
            )

            return jsonify({
                'success': False,
                'message': 'Account was created, but profile creation failed. '
                           'Please check Supabase profiles configuration.',
                'user_created': True
            }), 500

        # Supabase may return no session when email confirmation is enabled
        if not response.session:
            return jsonify({
                'success': True,
                'message': 'Account created successfully. Please verify your email before logging in.',
                'email_confirmation_required': True,
                'user': {
                    'id': response.user.id,
                    'email': response.user.email,
                    'full_name': profile_data['full_name']
                },
                'session': None
            }), 201

        # Session available
        return jsonify({
            'success': True,
            'message': 'Registration successful',
            'email_confirmation_required': False,
            'user': {
                'id': response.user.id,
                'email': response.user.email,
                'full_name': profile_data['full_name']
            },
            'session': {
                'access_token': response.session.access_token,
                'refresh_token': response.session.refresh_token
            }
        }), 201

    except Exception as e:
        error_message = str(e)
        logger.error(f"Registration error: {error_message}")

        if 'already registered' in error_message.lower():
            message = 'This email is already registered. Please login.'
        elif 'password' in error_message.lower():
            message = 'Password does not meet the required security rules.'
        elif 'email' in error_message.lower():
            message = 'Please enter a valid email address.'
        else:
            message = error_message

        return jsonify({
            'success': False,
            'message': message
        }), 400

@app.route('/api/auth/login', methods=['POST'])
def login():
    """Login user"""
    try:
        data = request.get_json()
        email = data.get('email')
        password = data.get('password')
        
        if not email or not password:
            return jsonify({'success': False, 'message': 'Email and password required'}), 400
        
        # Login with Supabase Auth
        response = supabase.auth.sign_in_with_password({
            'email': email,
            'password': password
        })
        
        if not response.user:
            return jsonify({'success': False, 'message': 'Login failed'}), 401
        
        # Get user profile
        profile = supabase_admin.table('profiles').select('*').eq('id', response.user.id).execute()
        profile_data = profile.data[0] if profile.data else {'full_name': response.user.email.split('@')[0]}
        
        return jsonify({
            'success': True,
            'message': 'Login successful',
            'user': {
                'id': response.user.id,
                'email': response.user.email,
                'full_name': profile_data.get('full_name', 'User')
            },
            'session': {
                'access_token': response.session.access_token,
                'refresh_token': response.session.refresh_token
            }
        })
    except Exception as e:
        logger.error(f"Login error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 401

@app.route('/api/auth/me', methods=['GET'])
@require_auth
def get_current_user():
    """Get current user information"""
    try:
        profile = supabase_admin.table('profiles').select('*').eq('id', request.user_id).execute()
        profile_data = profile.data[0] if profile.data else {}
        
        return jsonify({
            'success': True,
            'user': {
                'id': request.user_id,
                'email': request.user.user.email,
                'full_name': profile_data.get('full_name', 'User'),
                'phone': profile_data.get('phone'),
                'avatar_url': profile_data.get('avatar_url')
            }
        })
    except Exception as e:
        logger.error(f"Get user error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/auth/logout', methods=['POST'])
@require_auth
def logout():
    """Logout user"""
    try:
        # Supabase handles logout on client-side
        return jsonify({'success': True, 'message': 'Logged out successfully'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Categories
# ============================================================

@app.route('/api/categories', methods=['GET'])
def get_categories():
    """Get all categories"""
    try:
        response = supabase_admin.table('categories').select('*').order('display_order').execute()
        return jsonify({
            'success': True,
            'data': response.data
        })
    except Exception as e:
        logger.error(f"Get categories error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Restaurants
# ============================================================

@app.route('/api/restaurants', methods=['GET'])
def get_restaurants():
    """Get all restaurants with optional filtering"""
    try:
        query = supabase_admin.table('restaurants').select('*')
        
        # Filter by city
        city = request.args.get('city')
        if city:
            query = query.ilike('city', f'%{city}%')
        
        # Filter by cuisine
        cuisine = request.args.get('cuisine')
        if cuisine:
            query = query.ilike('cuisine', f'%{cuisine}%')
        
        # Filter by open status
        is_open = request.args.get('is_open')
        if is_open is not None:
            query = query.eq('is_open', is_open.lower() == 'true')
        
        # Order by rating
        response = query.order('rating', desc=True).execute()
        
        return jsonify({
            'success': True,
            'data': response.data
        })
    except Exception as e:
        logger.error(f"Get restaurants error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/restaurants/<restaurant_id>', methods=['GET'])
def get_restaurant(restaurant_id):
    """Get a specific restaurant with its food items"""
    try:
        # Get restaurant details
        restaurant_response = supabase_admin.table('restaurants').select('*').eq('id', restaurant_id).execute()
        if not restaurant_response.data:
            return jsonify({'success': False, 'message': 'Restaurant not found'}), 404
        
        restaurant = restaurant_response.data[0]
        
        # Get food items with category details
        food_response = supabase_admin.table('food_items').select('*, categories(name)').eq('restaurant_id', restaurant_id).eq('available', True).execute()
        
        # Group food by category
        categories_map = {}
        for item in food_response.data:
            category_name = item.get('categories', {}).get('name', 'Other')
            if category_name not in categories_map:
                categories_map[category_name] = []
            categories_map[category_name].append(item)
        
        # Get reviews
        reviews_response = supabase_admin.table('reviews').select('*').eq('restaurant_id', restaurant_id).execute()
         
        restaurant['food_items'] = food_response.data
        restaurant['food_by_category'] = categories_map
        restaurant['reviews'] = reviews_response.data
        
        return jsonify({
            'success': True,
            'data': restaurant
        })
    except Exception as e:
        logger.error(f"Get restaurant error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Food Items
# ============================================================

@app.route('/api/foods', methods=['GET'])
def get_foods():
    """Get food items with optional filtering"""
    try:
        query = supabase_admin.table('food_items').select('*, restaurants(name, cuisine, image_url)')
        
        # Filter by restaurant
        restaurant_id = request.args.get('restaurant_id')
        if restaurant_id:
            query = query.eq('restaurant_id', restaurant_id)
        
        # Filter by category
        category_id = request.args.get('category_id')
        if category_id:
            query = query.eq('category_id', category_id)
        
        # Filter by availability
        available = request.args.get('available')
        if available is not None:
            query = query.eq('available', available.lower() == 'true')
        
        # Search by name
        search = request.args.get('search')
        if search:
            query = query.ilike('name', f'%{search}%')
        
        response = query.order('name').execute()
        
        return jsonify({
            'success': True,
            'data': response.data
        })
    except Exception as e:
        logger.error(f"Get foods error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/foods/<food_id>', methods=['GET'])
def get_food(food_id):
    """Get a specific food item"""
    try:
        response = supabase_admin.table('food_items').select('*').eq('id', food_id).execute()
        if not response.data:
            return jsonify({'success': False, 'message': 'Food item not found'}), 404
        
        return jsonify({
            'success': True,
            'data': response.data[0]
        })
    except Exception as e:
        logger.error(f"Get food error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Cart
# ============================================================

@app.route('/api/cart', methods=['GET'])
@require_auth
def get_cart():
    """Get user's cart items"""
    try:
        response = supabase_admin.table('cart_items').select('*, food_items(name, price, image_url, available)').eq('user_id', request.user_id).execute()
        
        # Calculate cart total
        cart_items = response.data
        subtotal = 0
        for item in cart_items:
            price = item.get('price_at_add', 0)
            quantity = item.get('quantity', 0)
            subtotal += price * quantity
            item['food'] = item.get('food_items', {})
            del item['food_items']
        
        return jsonify({
            'success': True,
            'data': cart_items,
            'summary': {
                'subtotal': round(subtotal, 2),
                'item_count': sum(item.get('quantity', 0) for item in cart_items)
            }
        })
    except Exception as e:
        logger.error(f"Get cart error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/cart', methods=['POST'])
@require_auth
def add_to_cart():
    """Add item to cart"""
    try:
        data = request.get_json()
        food_item_id = data.get('food_item_id')
        quantity = data.get('quantity', 1)
        
        if not food_item_id:
            return jsonify({'success': False, 'message': 'Food item ID required'}), 400
        
        # Get food item details
        food_response = supabase_admin.table('food_items').select('*, restaurants(id)').eq('id', food_item_id).execute()
        if not food_response.data:
            return jsonify({'success': False, 'message': 'Food item not found'}), 404
        
        food = food_response.data[0]
        
        # Check if item already in cart
        existing = supabase_admin.table('cart_items').select('*').eq('user_id', request.user_id).eq('food_item_id', food_item_id).execute()
        
        if existing.data:
            # Update quantity
            new_quantity = existing.data[0]['quantity'] + quantity
            response = supabase_admin.table('cart_items').update({
                'quantity': new_quantity,
                'updated_at': datetime.now().isoformat()
            }).eq('id', existing.data[0]['id']).execute()
        else:
            # Insert new cart item
            cart_item = {
                'user_id': request.user_id,
                'food_item_id': food_item_id,
                'restaurant_id': food['restaurants']['id'],
                'quantity': quantity,
                'price_at_add': food['price'],
                'created_at': datetime.now().isoformat()
            }
            response = supabase_admin.table('cart_items').insert(cart_item).execute()
        
        return jsonify({
            'success': True,
            'message': 'Added to cart successfully'
        })
    except Exception as e:
        logger.error(f"Add to cart error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/cart/<cart_item_id>', methods=['PATCH'])
@require_auth
def update_cart_item(cart_item_id):
    """Update cart item quantity"""
    try:
        data = request.get_json()
        quantity = data.get('quantity')
        
        if quantity is None:
            return jsonify({'success': False, 'message': 'Quantity required'}), 400
        
        if quantity <= 0:
            # Delete item if quantity is 0 or less
            supabase_admin.table('cart_items').delete().eq('id', cart_item_id).eq('user_id', request.user_id).execute()
            return jsonify({
                'success': True,
                'message': 'Item removed from cart'
            })
        
        response = supabase_admin.table('cart_items').update({
            'quantity': quantity,
            'updated_at': datetime.now().isoformat()
        }).eq('id', cart_item_id).eq('user_id', request.user_id).execute()
        
        return jsonify({
            'success': True,
            'message': 'Cart updated successfully'
        })
    except Exception as e:
        logger.error(f"Update cart error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/cart/<cart_item_id>', methods=['DELETE'])
@require_auth
def remove_from_cart(cart_item_id):
    """Remove item from cart"""
    try:
        response = supabase_admin.table('cart_items').delete().eq('id', cart_item_id).eq('user_id', request.user_id).execute()
        return jsonify({
            'success': True,
            'message': 'Item removed from cart'
        })
    except Exception as e:
        logger.error(f"Remove from cart error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/cart/clear', methods=['DELETE'])
@require_auth
def clear_cart():
    """Clear user's cart"""
    try:
        supabase_admin.table('cart_items').delete().eq('user_id', request.user_id).execute()
        return jsonify({
            'success': True,
            'message': 'Cart cleared'
        })
    except Exception as e:
        logger.error(f"Clear cart error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Orders
# ============================================================

@app.route('/api/orders', methods=['POST'])
@require_auth
def create_order():
    """Create a new order"""
    try:
        data = request.get_json()
        
        # Validate required fields
        required = ['restaurant_id', 'delivery_address', 'delivery_city', 'payment_method']
        for field in required:
            if not data.get(field):
                return jsonify({'success': False, 'message': f'{field} is required'}), 400
        
        # Get cart items
        cart_response = supabase_admin.table('cart_items').select('*, food_items(name, price)').eq('user_id', request.user_id).execute()
        if not cart_response.data:
            return jsonify({'success': False, 'message': 'Cart is empty'}), 400
        
        cart_items = cart_response.data
        
        # Get restaurant details
        restaurant_response = supabase_admin.table('restaurants').select('*').eq('id', data['restaurant_id']).execute()
        if not restaurant_response.data:
            return jsonify({'success': False, 'message': 'Restaurant not found'}), 404
        
        restaurant = restaurant_response.data[0]
        
        # Calculate order totals
        items_for_calculation = [
            {'price': item.get('price_at_add', 0), 'quantity': item.get('quantity', 0)}
            for item in cart_items
        ]
        
        coupon_code = data.get('coupon_code')
        totals = calculate_order_total(
            items_for_calculation,
            restaurant.get('delivery_fee', 0),
            coupon_code
        )
        
        # Create order
        order_number = generate_order_number()
        order_data = {
            'user_id': request.user_id,
            'restaurant_id': data['restaurant_id'],
            'order_number': order_number,
            'status': 'Pending',
            'subtotal': totals['subtotal'],
            'delivery_fee': totals['delivery_fee'],
            'discount_amount': totals['discount_amount'],
            'tax_amount': totals['tax_amount'],
            'total_amount': totals['total'],
            'delivery_address': data['delivery_address'],
            'delivery_city': data['delivery_city'],
            'payment_method': data['payment_method'],
            'coupon_code': coupon_code,
            'special_instructions': data.get('special_instructions'),
            'estimated_delivery_time': (datetime.now() + timedelta(minutes=restaurant.get('delivery_time_minutes', 30))).isoformat()
        }
        
        order_response = supabase_admin.table('orders').insert(order_data).execute()
        if not order_response.data:
            return jsonify({'success': False, 'message': 'Failed to create order'}), 500
        
        order = order_response.data[0]
        
        # Create order items
        order_items = []
        for cart_item in cart_items:
            food = cart_item.get('food_items', {})
            order_item = {
                'order_id': order['id'],
                'food_item_id': cart_item['food_item_id'],
                'restaurant_id': data['restaurant_id'],
                'food_name': food.get('name', 'Unknown'),
                'quantity': cart_item['quantity'],
                'price_per_unit': cart_item['price_at_add'],
                'total_price': cart_item['price_at_add'] * cart_item['quantity']
            }
            order_items.append(order_item)
        
        if order_items:
            supabase_admin.table('order_items').insert(order_items).execute()
        
        # Clear cart
        supabase_admin.table('cart_items').delete().eq('user_id', request.user_id).execute()
        
        return jsonify({
            'success': True,
            'message': 'Order placed successfully',
            'data': {
                'order_id': order['id'],
                'order_number': order['order_number'],
                'total_amount': order['total_amount'],
                'status': order['status']
            }
        })
    except Exception as e:
        logger.error(f"Create order error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/orders', methods=['GET'])
@require_auth
def get_orders():
    """Get user's orders"""
    try:
        response = supabase_admin.table('orders').select('*, restaurants(name, image_url)').eq('user_id', request.user_id).order('created_at', desc=True).execute()
        
        return jsonify({
            'success': True,
            'data': response.data
        })
    except Exception as e:
        logger.error(f"Get orders error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/orders/<order_id>', methods=['GET'])
@require_auth
def get_order(order_id):
    """Get specific order details"""
    try:
        # Get order
        order_response = supabase_admin.table('orders').select('*, restaurants(name, image_url)').eq('id', order_id).eq('user_id', request.user_id).execute()
        if not order_response.data:
            return jsonify({'success': False, 'message': 'Order not found'}), 404
        
        order = order_response.data[0]
        
        # Get order items
        items_response = supabase_admin.table('order_items').select('*').eq('order_id', order_id).execute()
        order['items'] = items_response.data
        
        return jsonify({
            'success': True,
            'data': order
        })
    except Exception as e:
        logger.error(f"Get order error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/orders/<order_id>/status', methods=['PATCH'])
@require_auth
def update_order_status(order_id):
    """Update order status (admin only)"""
    try:
        data = request.get_json()
        status = data.get('status')
        
        if not status:
            return jsonify({'success': False, 'message': 'Status required'}), 400
        
        # Check if user is admin
        admin_check = supabase_admin.table('admin_users').select('user_id').eq('user_id', request.user_id).execute()
        if not admin_check.data:
            return jsonify({'success': False, 'message': 'Admin access required'}), 403
        
        # Update order status
        update_data = {'status': status, 'updated_at': datetime.now().isoformat()}
        if status == 'Delivered':
            update_data['delivered_at'] = datetime.now().isoformat()
        
        response = supabase_admin.table('orders').update(update_data).eq('id', order_id).execute()
        
        return jsonify({
            'success': True,
            'message': 'Order status updated'
        })
    except Exception as e:
        logger.error(f"Update order status error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Search
# ============================================================

@app.route('/api/search', methods=['GET'])
def search():
    """Search restaurants and food items by name, cuisine, category, or description"""
    try:
        query = request.args.get('q', '').strip()

        if len(query) < 1:
            return jsonify({
                'success': True,
                'data': {
                    'restaurants': [],
                    'food_items': []
                }
            })

        search_pattern = f'%{query}%'

        # Search restaurants
        restaurant_response = (
            supabase_admin
            .table('restaurants')
            .select('*')
            .or_(
                f'name.ilike.{search_pattern},'
                f'cuisine.ilike.{search_pattern},'
                f'description.ilike.{search_pattern}'
            )
            .order('rating', desc=True)
            .execute()
        )

        # Search food items
        food_response = (
            supabase_admin
            .table('food_items')
            .select('*, restaurants(name, cuisine, image_url)')
            .or_(
                f'name.ilike.{search_pattern},'
                f'description.ilike.{search_pattern}'
            )
            .eq('available', True)
            .order('name')
            .execute()
        )

        return jsonify({
            'success': True,
            'data': {
                'restaurants': restaurant_response.data or [],
                'food_items': food_response.data or []
            }
        })

    except Exception as e:
        logger.error(f"Search error: {str(e)}")
        return jsonify({
            'success': False,
            'message': str(e)
        }), 500
        
        # Get coupon
        response = supabase_admin.table('coupons').select('*').eq('code', coupon_code).eq('is_active', True).execute()
        if not response.data:
            return jsonify({'success': False, 'message': 'Invalid coupon code'}), 404
        
        coupon = response.data[0]
        
        # Check expiry
        expiry_date = datetime.fromisoformat(coupon['expiry_date'].replace('Z', '+00:00'))
        if expiry_date < datetime.now(expiry_date.tzinfo):
            return jsonify({'success': False, 'message': 'Coupon has expired'}), 400
        
        # Check usage limit
        if coupon.get('usage_limit') and coupon.get('used_count', 0) >= coupon['usage_limit']:
            return jsonify({'success': False, 'message': 'Coupon usage limit exceeded'}), 400
        
        # Check minimum order
        min_order = coupon.get('minimum_order_amount', 0)
        if subtotal < min_order:
            return jsonify({
                'success': False, 
                'message': f'Minimum order of Rs. {min_order} required'
            }), 400
        
        # Calculate discount
        if coupon['discount_type'] == 'percentage':
            discount = subtotal * coupon['discount_value'] / 100
            if coupon.get('max_discount_amount'):
                discount = min(discount, coupon['max_discount_amount'])
        else:  # fixed
            discount = min(coupon['discount_value'], subtotal)
        
        return jsonify({
            'success': True,
            'data': {
                'code': coupon['code'],
                'description': coupon['description'],
                'discount_amount': round(discount, 2),
                'discount_type': coupon['discount_type'],
                'message': f'Coupon applied! You saved Rs. {round(discount, 2)}'
            }
        })
    except Exception as e:
        logger.error(f"Validate coupon error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Reviews
# ============================================================

@app.route('/api/reviews', methods=['POST'])
@require_auth
def create_review():
    """Create a review for a restaurant"""
    try:
        data = request.get_json()
        restaurant_id = data.get('restaurant_id')
        rating = data.get('rating')
        comment = data.get('comment', '')
        order_id = data.get('order_id')
        
        if not restaurant_id or not rating:
            return jsonify({'success': False, 'message': 'Restaurant ID and rating required'}), 400
        
        # Check if user has ordered from this restaurant
        if order_id:
            order_check = supabase_admin.table('orders').select('*').eq('id', order_id).eq('user_id', request.user_id).execute()
            if not order_check.data:
                return jsonify({'success': False, 'message': 'Invalid order'}), 400
        
        # Create review
        review_data = {
            'user_id': request.user_id,
            'restaurant_id': restaurant_id,
            'rating': rating,
            'comment': comment,
            'order_id': order_id,
            'created_at': datetime.now().isoformat()
        }
        
        response = supabase_admin.table('reviews').insert(review_data).execute()
        
        # Update restaurant rating
        avg_rating_response = supabase_admin.table('reviews').select('rating').eq('restaurant_id', restaurant_id).execute()
        if avg_rating_response.data:
            ratings = [r['rating'] for r in avg_rating_response.data]
            avg_rating = sum(ratings) / len(ratings)
            supabase_admin.table('restaurants').update({
                'rating': round(avg_rating, 2),
                'review_count': len(ratings)
            }).eq('id', restaurant_id).execute()
        
        return jsonify({
            'success': True,
            'message': 'Review submitted successfully'
        })
    except Exception as e:
        logger.error(f"Create review error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/restaurants/<restaurant_id>/reviews', methods=['GET'])
def get_restaurant_reviews(restaurant_id):
    """Get reviews for a restaurant"""
    try:
        response = supabase_admin.table('reviews').select('*, profiles(full_name)').eq('restaurant_id', restaurant_id).order('created_at', desc=True).execute()
        
        return jsonify({
            'success': True,
            'data': response.data
        })
    except Exception as e:
        logger.error(f"Get reviews error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Profile
# ============================================================

@app.route('/api/profile', methods=['GET'])
@require_auth
def get_profile():
    """Get user profile"""
    try:
        response = supabase_admin.table('profiles').select('*').eq('id', request.user_id).execute()
        if not response.data:
            return jsonify({'success': False, 'message': 'Profile not found'}), 404
        
        return jsonify({
            'success': True,
            'data': response.data[0]
        })
    except Exception as e:
        logger.error(f"Get profile error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/profile', methods=['PATCH'])
@require_auth
def update_profile():
    """Update user profile"""
    try:
        data = request.get_json()
        allowed_fields = ['full_name', 'phone', 'avatar_url', 'address', 'city']
        update_data = {k: v for k, v in data.items() if k in allowed_fields}
        update_data['updated_at'] = datetime.now().isoformat()
        
        response = supabase_admin.table('profiles').update(update_data).eq('id', request.user_id).execute()
        
        return jsonify({
            'success': True,
            'message': 'Profile updated successfully'
        })
    except Exception as e:
        logger.error(f"Update profile error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Addresses
# ============================================================

@app.route('/api/addresses', methods=['GET'])
@require_auth
def get_addresses():
    """Get user's addresses"""
    try:
        response = supabase_admin.table('addresses').select('*').eq('user_id', request.user_id).order('is_default', desc=True).execute()
        return jsonify({
            'success': True,
            'data': response.data
        })
    except Exception as e:
        logger.error(f"Get addresses error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/addresses', methods=['POST'])
@require_auth
def create_address():
    """Create a new address"""
    try:
        data = request.get_json()
        required = ['full_name', 'phone', 'address_line1', 'city']
        for field in required:
            if not data.get(field):
                return jsonify({'success': False, 'message': f'{field} is required'}), 400
        
        address_data = {
            'user_id': request.user_id,
            'full_name': data['full_name'],
            'phone': data['phone'],
            'address_line1': data['address_line1'],
            'address_line2': data.get('address_line2'),
            'city': data['city'],
            'landmark': data.get('landmark'),
            'latitude': data.get('latitude'),
            'longitude': data.get('longitude'),
            'is_default': data.get('is_default', False),
            'created_at': datetime.now().isoformat()
        }
        
        # If this is default, unset other defaults
        if address_data['is_default']:
            supabase_admin.table('addresses').update({'is_default': False}).eq('user_id', request.user_id).execute()
        
        response = supabase_admin.table('addresses').insert(address_data).execute()
        
        return jsonify({
            'success': True,
            'message': 'Address added successfully'
        })
    except Exception as e:
        logger.error(f"Create address error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# API - Admin
# ============================================================

@app.route('/api/admin/dashboard', methods=['GET'])
@require_admin
def admin_dashboard():
    """Get admin dashboard statistics"""
    try:
        # Count restaurants
        restaurants_count = supabase_admin.table('restaurants').select('id', count='exact').execute()
        
        # Count food items
        food_count = supabase_admin.table('food_items').select('id', count='exact').execute()
        
        # Count users
        users_count = supabase_admin.table('profiles').select('id', count='exact').execute()
        
        # Count orders by status
        orders_all = supabase_admin.table('orders').select('id', count='exact').execute()
        orders_pending = supabase_admin.table('orders').select('id', count='exact').eq('status', 'Pending').execute()
        orders_delivered = supabase_admin.table('orders').select('id', count='exact').eq('status', 'Delivered').execute()
        
        # Calculate total sales (delivered orders)
        sales_response = supabase_admin.table('orders').select('total_amount').eq('status', 'Delivered').execute()
        total_sales = sum(o['total_amount'] for o in sales_response.data) if sales_response.data else 0
        
        return jsonify({
            'success': True,
            'data': {
                'total_restaurants': restaurants_count.count,
                'total_food_items': food_count.count,
                'total_users': users_count.count,
                'total_orders': orders_all.count,
                'pending_orders': orders_pending.count,
                'completed_orders': orders_delivered.count,
                'total_sales': round(total_sales, 2)
            }
        })
    except Exception as e:
        logger.error(f"Admin dashboard error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/restaurants', methods=['POST'])
@require_admin
def admin_create_restaurant():
    """Admin: Create a restaurant"""
    try:
        data = request.get_json()
        required = ['name', 'cuisine']
        for field in required:
            if not data.get(field):
                return jsonify({'success': False, 'message': f'{field} is required'}), 400
        
        restaurant_data = {
            'name': data['name'],
            'description': data.get('description'),
            'cuisine': data['cuisine'],
            'image_url': data.get('image_url'),
            'cover_image_url': data.get('cover_image_url'),
            'delivery_time_minutes': data.get('delivery_time_minutes', 30),
            'delivery_fee': data.get('delivery_fee', 0),
            'minimum_order': data.get('minimum_order', 0),
            'is_open': data.get('is_open', True),
            'discount_percent': data.get('discount_percent', 0),
            'discount_label': data.get('discount_label'),
            'address': data.get('address'),
            'city': data.get('city'),
            'created_at': datetime.now().isoformat()
        }
        
        response = supabase_admin.table('restaurants').insert(restaurant_data).execute()
        
        return jsonify({
            'success': True,
            'message': 'Restaurant created successfully',
            'data': response.data[0] if response.data else None
        })
    except Exception as e:
        logger.error(f"Admin create restaurant error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/restaurants/<restaurant_id>', methods=['PATCH'])
@require_admin
def admin_update_restaurant(restaurant_id):
    """Admin: Update a restaurant"""
    try:
        data = request.get_json()
        allowed_fields = ['name', 'description', 'cuisine', 'image_url', 'cover_image_url', 
                         'delivery_time_minutes', 'delivery_fee', 'minimum_order', 'is_open',
                         'discount_percent', 'discount_label', 'address', 'city']
        update_data = {k: v for k, v in data.items() if k in allowed_fields}
        update_data['updated_at'] = datetime.now().isoformat()
        
        response = supabase_admin.table('restaurants').update(update_data).eq('id', restaurant_id).execute()
        
        return jsonify({
            'success': True,
            'message': 'Restaurant updated successfully'
        })
    except Exception as e:
        logger.error(f"Admin update restaurant error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/restaurants/<restaurant_id>', methods=['DELETE'])
@require_admin
def admin_delete_restaurant(restaurant_id):
    """Admin: Delete a restaurant"""
    try:
        supabase_admin.table('restaurants').delete().eq('id', restaurant_id).execute()
        return jsonify({
            'success': True,
            'message': 'Restaurant deleted successfully'
        })
    except Exception as e:
        logger.error(f"Admin delete restaurant error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/foods', methods=['POST'])
@require_admin
def admin_create_food():
    """Admin: Create a food item"""
    try:
        data = request.get_json()
        required = ['restaurant_id', 'category_id', 'name', 'price']
        for field in required:
            if not data.get(field):
                return jsonify({'success': False, 'message': f'{field} is required'}), 400
        
        food_data = {
            'restaurant_id': data['restaurant_id'],
            'category_id': data['category_id'],
            'name': data['name'],
            'description': data.get('description'),
            'price': data['price'],
            'image_url': data.get('image_url'),
            'available': data.get('available', True),
            'is_veg': data.get('is_veg', False),
            'preparation_time_minutes': data.get('preparation_time_minutes', 15),
            'calories': data.get('calories'),
            'created_at': datetime.now().isoformat()
        }
        
        response = supabase_admin.table('food_items').insert(food_data).execute()
        
        return jsonify({
            'success': True,
            'message': 'Food item created successfully',
            'data': response.data[0] if response.data else None
        })
    except Exception as e:
        logger.error(f"Admin create food error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/foods/<food_id>', methods=['PATCH'])
@require_admin
def admin_update_food(food_id):
    """Admin: Update a food item"""
    try:
        data = request.get_json()
        allowed_fields = ['name', 'description', 'price', 'category_id', 'image_url', 
                         'available', 'is_veg', 'preparation_time_minutes', 'calories']
        update_data = {k: v for k, v in data.items() if k in allowed_fields}
        update_data['updated_at'] = datetime.now().isoformat()
        
        response = supabase_admin.table('food_items').update(update_data).eq('id', food_id).execute()
        
        return jsonify({
            'success': True,
            'message': 'Food item updated successfully'
        })
    except Exception as e:
        logger.error(f"Admin update food error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/foods/<food_id>', methods=['DELETE'])
@require_admin
def admin_delete_food(food_id):
    """Admin: Delete a food item"""
    try:
        supabase_admin.table('food_items').delete().eq('id', food_id).execute()
        return jsonify({
            'success': True,
            'message': 'Food item deleted successfully'
        })
    except Exception as e:
        logger.error(f"Admin delete food error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/orders', methods=['GET'])
@require_admin
def admin_get_orders():
    """Admin: Get all orders"""
    try:
        response = supabase_admin.table('orders').select('*, restaurants(name)').order('created_at', desc=True).execute()
        return jsonify({
            'success': True,
            'data': response.data
        })
    except Exception as e:
        logger.error(f"Admin get orders error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/coupons', methods=['GET'])
@require_admin
def admin_get_coupons():
    """Admin: Get all coupons"""
    try:
        response = supabase_admin.table('coupons').select('*').order('created_at', desc=True).execute()
        return jsonify({
            'success': True,
            'data': response.data
        })
    except Exception as e:
        logger.error(f"Admin get coupons error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/admin/coupons', methods=['POST'])
@require_admin
def admin_create_coupon():
    """Admin: Create a coupon"""
    try:
        data = request.get_json()
        required = ['code', 'discount_type', 'discount_value', 'expiry_date']
        for field in required:
            if not data.get(field):
                return jsonify({'success': False, 'message': f'{field} is required'}), 400
        
        coupon_data = {
            'code': data['code'].upper().strip(),
            'description': data.get('description'),
            'discount_type': data['discount_type'],
            'discount_value': data['discount_value'],
            'minimum_order_amount': data.get('minimum_order_amount', 0),
            'max_discount_amount': data.get('max_discount_amount'),
            'expiry_date': data['expiry_date'],
            'usage_limit': data.get('usage_limit', 1),
            'is_active': data.get('is_active', True),
            'created_at': datetime.now().isoformat()
        }
        
        response = supabase_admin.table('coupons').insert(coupon_data).execute()
        
        return jsonify({
            'success': True,
            'message': 'Coupon created successfully'
        })
    except Exception as e:
        logger.error(f"Admin create coupon error: {str(e)}")
        return jsonify({'success': False, 'message': str(e)}), 500

# ============================================================
# ERROR HANDLERS
# ============================================================

@app.errorhandler(404)
def not_found(error):
    return jsonify({'success': False, 'message': 'Resource not found'}), 404

@app.errorhandler(500)
def internal_error(error):
    logger.error(f"Internal server error: {str(error)}")
    return jsonify({'success': False, 'message': 'Internal server error'}), 500

# ============================================================
# MAIN
# ============================================================

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)